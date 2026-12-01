# -*- coding: utf-8 -*-
"""agent_pure.py —— 纯模型版 v2：脚本预查数据 + 单次生成

## 用户的三次纠正 + 一次质疑

① 「把所有规则去掉，纯去让模型识别意图作出回」
② 「不是应该去让模型对应地方查找数据吗，怎么成了塞上下文」
③ 「加快模型查找速度你倒是可以用脚本辅助，数据都打过标签」
④ 「速度是不是比之前慢啊」

## v1 的问题：慢

两轮工具调用：
    第1轮 模型想"调什么工具"   1-8s
    工具执行                    1ms
    第2轮 模型生成回答         4-12s
    ────────────────────────────
    合计                       8-13s

实测瓶颈：34 tok/s 生成速度（4B Q8 硬限制），生成 250 token = 7.4s。

## v2 的改法：脚本预查 + 一次生成

    脚本按标签索引预查（1ms）→ 数据塞进「资料」
    模型一次生成             → 2-5s
    ────────────────────────────
    合计                     2-5s

**这是不是又变成规则了？不是。** 区别在于：

    ✗ 规则拦截：判断用户意图 → 只走某条路径 → 改写模型输出
    ✓ 脚本预查：把相关数据备好 → 模型自己决定怎么用 → 不碰输出

脚本只做「按标签取数据」，1ms；判断和表达全在模型。

## 预查什么

用标签索引把**所有可能相关的数据**都备好，让模型自己挑：

    · 从用户话里认出预算/品类/品牌/规格 → 查机型
    · 认不出 → 给「库里有什么」的概览
    · 提到配件词 → 查配件
    · 上一轮在说某台 → 带上那台详情

这些是"取哪些数据"，不是"判断用户想干什么"。
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import core

OLLAMA = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
MODEL = os.environ.get("MODEL", "route-v10-q8")
NUM_CTX = int(os.environ.get("WB_NUM_CTX", "8192"))
NUM_PREDICT = int(os.environ.get("WB_NUM_PREDICT", "280"))

SYS = """你是电脑选机助手。下面「资料」里是程序按用户的说法查好的真实数据。

## 怎么用资料

资料可能包含：机型清单、配件清单、某台的详细参数、统计数字。
**只能引用资料里出现的数字**。资料里没有的，就说没有，说清差在哪。

## 数据边界

- 机型库全是笔记本（轻薄本 + 游戏本）
- 台式机是拼装的，资料里给的是配件清单（显卡/CPU/内存/固态…）

## 诚信底线

1. 不估算、不推算、不加减（不说"贵了 800""强 20%"）
2. 没保修数据不说保修几年；没帧数数据不说"能跑 60 帧""够用不卡"
3. 别编机型。资料里没有 MacBook/ROG/XPS 这类，就说库里没有
4. **说人话**，不要念参数表，不要套"结论+理由+提醒"三段式
5. **长度：推荐类 3-5 句**。一台 + 关键理由 + 一个要注意的点。
   要清单（"有哪些显卡""所有联想的"）才展开列。
6. 用户闲聊或抱怨（"太贵了""你好"）就正常回一句，别硬塞推荐
"""


# ══════════════════════════════════════════════════════════════════
# 标签索引（启动建一次，之后 0-1ms）
# ══════════════════════════════════════════════════════════════════

_IDX = {}


def _norm_gpu(v):
    if not v:
        return ""
    k = re.sub(r"\s+", "", str(v)).upper()
    if k in ("核显", "集显", "核心显卡", "集成显卡", "INTEGRATED"):
        return "核显"
    if k in ("无", "NONE", "无独显"):
        return "无显卡"
    if k in ("独显", "独立显卡", "DISCRETE"):
        return "独显"
    return re.sub(r"^(RTX|GTX|RX)(\d)", r"\1 \2", k)


def _build_index():
    if _IDX.get("ready"):
        return _IDX
    try:
        pool = core.pool_offers()
    except Exception:
        pool = []
    _IDX.update({"pool": pool, "gpu": {}, "cpu": {}, "brand": {},
                 "cat": {}, "byname": {}, "ram": {}})

    for o in pool:
        g = _norm_gpu(o.get("gpuModel"))
        if g:
            _IDX["gpu"].setdefault(g, []).append(o)
        c = re.sub(r"\s+", " ", str(o.get("chip") or "")).strip()
        if c:
            _IDX["cpu"].setdefault(c, []).append(o)
        b = o.get("brand") or "未知"
        _IDX["brand"].setdefault(b, []).append(o)
        ct = o.get("cat") or ""
        if ct:
            _IDX["cat"].setdefault(ct, []).append(o)

        nm = (o.get("name") or "").lower()
        if nm:
            _IDX["byname"][nm] = o
            _IDX["byname"][nm.replace(" ", "")] = o
            _nb = nm.replace(" ", "")
            for _p in ("联想", "华硕", "惠普", "戴尔", "华为", "荣耀", "小米",
                       "神舟", "雷神", "宏碁", "微星", "机械革命", "七彩虹"):
                if _nb.startswith(_p):
                    _IDX["byname"].setdefault(_nb[len(_p):], o)

        m = re.search(r"(\d{2})\s*G\s*\+", o.get("spec") or "")
        if m:
            _IDX["ram"].setdefault(m.group(1) + "G", []).append(o)

    _IDX["ready"] = True
    return _IDX


def _fmt(o, full=False):
    bits = [o.get("name") or ""]
    if o.get("price"):
        bits.append("¥%g" % o["price"])
    cn = {"thin": "轻薄本", "gaming": "游戏本"}.get(o.get("cat") or "")
    if cn:
        bits.append(cn)
    if o.get("spec"):
        bits.append(o["spec"])
    if o.get("weightKg"):
        bits.append("%.2fkg" % o["weightKg"])
    if o.get("url"):
        bits.append(o["url"])
    if o.get("hasReview"):
        bits.append("有评价")
    line = " | ".join(bits)
    if full:
        ex = []
        if o.get("pros"):
            ex.append("优点：" + "；".join(o["pros"])[:130])
        if o.get("cons"):
            ex.append("缺点：" + "；".join(o["cons"])[:130])
        if o.get("caution"):
            ex.append("要提醒：" + str(o["caution"])[:100])
        if o.get("ports"):
            ex.append("接口：" + "、".join(o["ports"])[:80])
        if o.get("warrantyYears"):
            ex.append("质保：%s 年" % o["warrantyYears"])
        if ex:
            line += "\n    " + " | ".join(ex)
    return line


# ══════════════════════════════════════════════════════════════════
# 预查：从用户话里取线索，按标签查数据（不是判断意图）
# ══════════════════════════════════════════════════════════════════

_BRANDS = ("联想", "华硕", "惠普", "戴尔", "华为", "荣耀", "小米", "神舟",
           "雷神", "宏碁", "微星", "机械革命", "七彩虹", "ThinkPad",
           "ThinkBook", "小新", "拯救者", "天选", "无界", "极光", "暗影精灵",
           "战66", "MateBook", "MagicBook")

_PART_KIND = {
    "gpu": ("显卡", "gpu", "显存", "rtx", "gtx", "独显"),
    "cpu": ("cpu", "处理器"),
    "ram": ("内存", "内存条"),
    "ssd": ("固态", "ssd"),
    "storage": ("硬盘", "机械硬盘"),
    "motherboard": ("主板",),
    "psu": ("电源",),
    "case": ("机箱",),
    "cooler": ("散热", "水冷", "风冷"),
}


def _pick_part(text):
    t = (text or "").lower()
    for kind, words in _PART_KIND.items():
        for w in words:
            if w in t:
                return kind
    return None


def _pick_budget(text):
    """从话里读预算。读不到返回 None。"""
    t = text or ""
    m = re.search(r"(\d+(?:\.\d+)?)\s*[wW万]", t)
    if m:
        return int(float(m.group(1)) * 10000)
    m = re.search(r"(\d{3,6})\s*(?:元|块|以内|左右|以下)?", t)
    if m:
        v = int(m.group(1))
        if 500 <= v <= 100000:
            return v
    m = re.search(r"([一二三四五六七八九十两]+)\s*万", t)
    if m:
        cn = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        s = m.group(1)
        if len(s) == 1 and s in cn:
            return cn[s] * 10000
    return None


def _pick_cat(text):
    t = text or ""
    if re.search(r"游戏本|打游戏|3A|3a|网游|吃鸡|永劫|原神|LOL", t):
        return "gaming"
    if re.search(r"轻薄本|办公|上课|写代码|编程|出差|通勤|便携|轻", t):
        return "thin"
    return None


def _pick_exclude(text):
    """从话里读「不要 X」。这是**用户说的硬条件**，
    预查时就排掉，不让模型看到再去自己想起来。"""
    t = (text or "").lower()
    ban = []
    if re.search(r"不要\s*amd|不要锐龙|不要\s*ryzen|不要红厂", t):
        ban.append("amd")
    if re.search(r"不要\s*intel|不要库睿|不要英特尔", t):
        ban.append("intel")
    if re.search(r"不要\s*nvidia|不要英伟达", t):
        ban.append("nvidia")
    for b in ("联想", "华硕", "惠普", "戴尔", "华为", "荣耀",
              "机械革命", "微星", "神舟", "雷神", "宏碁"):
        if re.search(r"不要\s*" + b, text or ""):
            ban.append(b)
    return ban


def _has_ban(o, bans):
    """这台是不是命中了用户的排除条件。"""
    if not bans:
        return False
    blob = ((o.get("name") or "") + (o.get("spec") or "")
            + (o.get("chip") or "") + (o.get("brand") or "")
            + (o.get("gpuModel") or "")).lower()
    for b in bans:
        if b == "amd":
            if re.search(r"amd|ryzen|锐龙|radeon", blob):
                return True
        elif b == "intel":
            if re.search(r"intel|库睿|英特尔|core i", blob):
                return True
        elif b == "nvidia":
            if re.search(r"nvidia|rtx|gtx|geforce", blob):
                return True
        elif b in blob:
            return True
    return False


def _pick_keyword(text):
    t = text or ""
    for b in _BRANDS:
        if b.lower() in t.lower():
            return b
    m = re.search(r"(RTX\s*\d{3,4}|GTX\s*\d{3,4}|RX\s*\d{4}|"
                  r"\d{2}\s*G)", t, re.I)
    if m:
        return m.group(1)
    return None


def _gather(user_text, known):
    """按标签预查数据。全部 0-1ms。"""
    idx = _build_index()
    pool = idx["pool"]
    blocks = []

    part = _pick_part(user_text)
    budget = _pick_budget(user_text)
    # _gather_excl
    # 用户说「不要 AMD」这类 → 预查就排掉，别让模型看到再自己想起来。
    # 实测：说了「不要amd」，模型推的却是锐龙（因为资料里有）。
    bans = _pick_exclude(user_text)
    cat = _pick_cat(user_text) or (known or {}).get("cat")
    kw = _pick_keyword(user_text)

    # ── ① 问配件 ──
    if part:
        try:
            here = os.path.dirname(os.path.abspath(__file__))
            p = os.path.join(here, "..", "..", "data", "parts.json")
            data = json.load(open(p, encoding="utf-8"))
            node = data.get(part) or {}
            items = node.get("items") or []
            if items:
                label = node.get("label") or part
                lines = ["## %s配件（%d 个）" % (label, len(items))]
                for x in items[:40]:
                    pr = x.get("price")
                    lines.append("%s | %s | %s"
                                 % (x.get("name") or "",
                                    ("¥%g" % pr) if pr else "-",
                                    x.get("url") or ""))
                blocks.append("\n".join(lines))
        except Exception:
            pass

    # ── ② 上一轮在说的那台 ──
    lf = (known or {}).get("_lastFocus")
    if lf:
        try:
            o = core.get_offer(lf)
            if o and (re.search(r"它|这台|那台|这个|多重|保修|屏幕|散热|"
                                r"接口|续航|能加|能换|怎么样", user_text or "")
                      or not (budget or cat or kw)):
                blocks.append("## 刚才在说的那台\n" + _fmt(o, full=True))
        except Exception:
            pass

    # ── ③ 按品牌/规格直接命中 ──
    if kw:
        hit = []
        k = kw.lower().replace(" ", "")
        for o in pool:
            blob = ((o.get("name") or "") + (o.get("spec") or "")
                    + (o.get("brand") or "") + (o.get("gpuModel") or "")
                    + (o.get("chip") or "")).lower().replace(" ", "")
            if k in blob:
                hit.append(o)
        if hit:
            if budget:
                hit = [o for o in hit if (o.get("price") or 9e9) <= budget]
            hit = [o for o in hit if not _has_ban(o, bans)]
            hit.sort(key=lambda o: o.get("price") or 9e9)
            lines = ["## 「%s」相关机型（%d 台，按价格升序）" % (kw, len(hit))]
            for o in hit[:20]:
                lines.append(_fmt(o))
            blocks.append("\n".join(lines))

    # ── ④ 按品类+预算查 ──
    if (cat or budget) and not kw:
        cand = pool
        if cat and cat in idx["cat"]:
            cand = idx["cat"][cat]
        if budget:
            cand = [o for o in cand if (o.get("price") or 9e9) <= budget]
        cand = [o for o in cand if not _has_ban(o, bans)]
        if cand:
            cand = sorted(cand, key=lambda o: o.get("price") or 9e9)
            cond = []
            if cat:
                cond.append({"thin": "轻薄本", "gaming": "游戏本"}.get(cat, cat))
            if budget:
                cond.append("¥%g 以内" % budget)
            _ban_note = ("（已排除：%s）" % "、".join(bans)) if bans else ""
            lines = ["## %s 的机型（%d 台，按价格升序）%s"
                     % ("、".join(cond), len(cand), _ban_note)]
            for o in cand[:20]:
                lines.append(_fmt(o))
            if len(cand) > 20:
                lines.append("...还有 %d 台" % (len(cand) - 20))
            blocks.append("\n".join(lines))
        else:
            cond = []
            if cat:
                cond.append({"thin": "轻薄本", "gaming": "游戏本"}.get(cat, cat))
            if budget:
                cond.append("¥%g 以内" % budget)
            blocks.append("## 查询结果\n库里没有符合条件的机型（%s）。"
                          % "、".join(cond))

    # ── ⑤ 问统计 ──
    if re.search(r"有哪些|都有什么|多少台|几台|分布|统计|平均|最便宜|最贵",
                 user_text or "") and not blocks:
        if re.search(r"显卡|gpu", (user_text or "").lower()):
            src = {}
            for o in pool:
                g = _norm_gpu(o.get("gpuModel"))
                if g:
                    src[g] = src.get(g, 0) + 1
            lines = ["## 显卡分布（%d 台）" % len(pool)]
            for k2, n2 in sorted(src.items(), key=lambda kv: -kv[1])[:15]:
                lines.append("%s %d 台" % (k2, n2))
            blocks.append("\n".join(lines))
        elif re.search(r"品牌", user_text or ""):
            lines = ["## 品牌分布"]
            for b, xs in sorted(idx["brand"].items(),
                                key=lambda kv: -len(kv[1]))[:15]:
                lines.append("%s %d 台" % (b, len(xs)))
            blocks.append("\n".join(lines))
        elif re.search(r"cpu|处理器", (user_text or "").lower()):
            src = {}
            for o in pool:
                c = re.sub(r"\s+", " ", str(o.get("chip") or "")).strip()
                if c:
                    src[c] = src.get(c, 0) + 1
            lines = ["## CPU 分布（%d 台）" % len(pool)]
            for k2, n2 in sorted(src.items(), key=lambda kv: -kv[1])[:15]:
                lines.append("%s %d 台" % (k2, n2))
            blocks.append("\n".join(lines))
        else:
            ps = sorted(o["price"] for o in pool if o.get("price"))
            if ps:
                blocks.append("## 库概况\n%d 台笔记本，价格 ¥%g 到 ¥%g，中位 ¥%g"
                              % (len(ps), ps[0], ps[-1], ps[len(ps) // 2]))

    # ── ⑥ 兜底：什么线索都没有，给概况 ──
    if not blocks:
        cn = {"thin": "轻薄本", "gaming": "游戏本"}
        parts = ["%s %d 台" % (cn.get(k, k), len(v))
                 for k, v in idx["cat"].items()]
        ps = sorted(o["price"] for o in pool if o.get("price"))
        blocks.append("## 库概况\n机型库共 %d 台笔记本（%s），价格 ¥%g 到 ¥%g。\n"
                      "台式机是拼装的，配件另算。"
                      % (len(pool), "、".join(parts),
                         ps[0] if ps else 0, ps[-1] if ps else 0))

    return blocks, {"budget": budget, "cat": cat}


def _ollama(msgs, npred=None):
    body = {"model": MODEL, "messages": msgs, "stream": False,
            "options": {"num_predict": npred or NUM_PREDICT,
                        "temperature": 0, "num_ctx": NUM_CTX}}
    d = json.dumps(body, ensure_ascii=False).encode("utf-8")
    import urllib.request
    req = urllib.request.Request(
        OLLAMA + "/api/chat", data=d,
        headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=180) as r:
        o = json.loads(r.read().decode("utf-8"))
    return (o.get("message") or {}).get("content") or ""


def warmup():
    """预热：把模型 load 进显存，省掉首次 7 秒。"""
    try:
        _ollama([{"role": "user", "content": "hi"}], npred=5)
        return True
    except Exception:
        return False


def answer(user_text, known=None, asked=None, last_stage=None,
           seen=None, focus=None, verbose=False, history=None):
    import agent as base

    t0 = time.time()
    blocks, picked = _gather(user_text or "", known or {})

    body = "\n\n".join(blocks)

    # 上一轮的话（有就带上，让模型知道在聊什么）
    ctx = ""
    if history:
        hs = [h for h in history[-4:]
              if h.get("role") in ("user", "assistant") and h.get("content")]
        if hs:
            ctx = "## 前面聊过\n" + "\n".join(
                "%s：%s" % ("用户" if h["role"] == "user" else "你",
                            str(h["content"])[:80]) for h in hs) + "\n\n"

    msgs = [
        {"role": "system", "content": SYS},
        {"role": "user", "content": ctx + "## 资料\n" + body
                                    + "\n\n## 用户说\n" + (user_text or "")},
    ]

    try:
        reply = _ollama(msgs).strip()
    except Exception as e:
        reply = "（模型调用失败：%s）" % str(e)[:80]

    try:
        reply = base._linkify_models(reply)
    except Exception:
        pass

    # 状态：只记用户说过的条件 + 回答里提到的第一台
    new_known = dict(known or {})
    if picked.get("budget"):
        new_known["budget"] = picked["budget"]
    if picked.get("cat"):
        new_known["cat"] = picked["cat"]
    try:
        for o in _IDX.get("pool") or []:
            nm = o.get("name") or ""
            if len(nm) >= 4 and nm in (reply or ""):
                new_known["_lastFocus"] = o.get("id")
                break
    except Exception:
        pass

    return {
        "stage": "pure",
        "slots": dict(new_known),
        "known": new_known,
        "reply": reply,
        "focus": new_known.get("_lastFocus"),
        "focusName": None,
        "asked": list(asked or []),
        "seen": list(seen or []),
        "questions": [], "warnings": [],
        "outside_products": [], "untraceable_numbers": [],
        "fabricated_words": [],
        "ms": int((time.time() - t0) * 1000),
    }
