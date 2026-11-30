# -*- coding: utf-8 -*-
"""agent_pure.py —— 纯模型版：脚本查数据（利用已有标签），模型只管表达

## 用户的判断（第三次纠正，最关键）

> 「加快模型查找速度你倒是可以用脚本辅助，毕竟我们的数据是都打过标签的」
> 「我们的初衷就是，规整兜底，兜底是模型不知道输出什么不让他乱输出，
>   你倒好，反过来了，模型知道输出什么，你不让他输出」

## 三层分工

### ① 数据层（脚本）—— 用标签索引，毫秒级

数据是结构化的，`gpuModel` / `chip` / `cat` / `price` / `brand` / `perf`
都是独立字段。查「有哪些显卡」根本不用模型解析文本 ——
一个 Counter 就出结果，10ms。

**这是脚本该做的事，也是唯一该做的事。**

### ② 模型层 —— 判断 + 表达

模型拿到"用户原话 + 脚本查好的结构化数据"，自己决定：
  · 该不该查、查什么（工具调用，0.6-7.8s 实测）
  · 拿到数据后怎么说、说几句、什么顺序、什么语气

### ③ 规则层 —— 只在模型不知道说什么时兜底

**不做**：猜品类、推断预算、问槽位、判断意图、改写输出、编造检查后重写

**只做**：工具查不到时，如实返回「没有」— 模型自己会说没数据

## 相比上一版的改进：标签索引

上一版 `stats` 用正则从 spec 里抽显卡型号 —— 慢且容易串（CPU 混进显卡）。
这一版直接读 `gpuModel` / `chip` 字段，准确且快 100 倍。
"""
import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import core

OLLAMA = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
MODEL = os.environ.get("MODEL", "route-v10-q8")
NUM_CTX = int(os.environ.get("WB_NUM_CTX", "16384"))
MAX_ROUNDS = 4

# ══════════════════════════════════════════════════════════════════
# 标签索引：启动时建一次，之后毫秒级查
# ══════════════════════════════════════════════════════════════════

_IDX = {}


def _build_index():
    """把 228 台机器按标签建倒排索引。"""
    if _IDX.get("ready"):
        return _IDX

    try:
        pool = core.pool_offers()
    except Exception:
        pool = []

    _IDX["pool"] = pool
    _IDX["gpu"] = {}
    _IDX["cpu"] = {}
    _IDX["brand"] = {}
    _IDX["cat"] = {}
    _IDX["byname"] = {}

    for o in pool:
        # 显卡（直接读字段，不解析文本）
        g = _norm_gpu(o.get("gpuModel"))
        if g:
            _IDX["gpu"].setdefault(g, []).append(o)

        # CPU（chip 是独立字段）
        c = o.get("chip") or ""
        if c:
            _IDX["cpu"].setdefault(c, []).append(o)

        # 品牌
        b = o.get("brand") or "未知"
        _IDX["brand"].setdefault(b, []).append(o)

        # 品类
        ct = o.get("cat") or ""
        if ct:
            _IDX["cat"].setdefault(ct, []).append(o)

        # 名字索引（用于 get_model 快查）
        # ⚠️ 必须归一化空格——库里叫「联想小新 16」，
        #    用户说「小新16」。不归一化就查不到。
        nm = (o.get("name") or "").lower()
        if nm:
            _IDX["byname"][nm] = o
            _IDX["byname"][nm.replace(" ", "")] = o
            # 去掉品牌前缀也存一份
            _nb = nm.replace(" ", "")
            for _pfx in ("联想", "华硕", "惠普", "戴尔", "华为",
                         "荣耀", "小米", "神舟", "雷神", "宏碁", "微星",
                         "机械革命", "七彩虹", "惠普星", "ThinkPad"):
                if _nb.startswith(_pfx.lower()):
                    _IDX["byname"].setdefault(_nb[len(_pfx):], o)

    # 内存规格索引（16G/32G）
    _IDX["ram"] = {}
    for o in pool:
        sp = o.get("spec") or ""
        m = re.search(r"(\d{2})\s*G\s*\+", sp)
        if m:
            _IDX["ram"].setdefault(m.group(1) + "G", []).append(o)

    _IDX["ready"] = True
    return _IDX


def _norm_gpu(v):
    """显卡名归一化。库里混着「RTX5060」和「RTX 5060」，
    还有「核显/集显/无/独显」这类中文标签。
    不归一化，统计出来就是重复的。"""
    if not v:
        return ""
    k = re.sub(r"\s+", "", str(v)).upper()
    # 中文标签合并
    if k in ("核显", "集显", "核心显卡", "集成显卡", "INTEGRATED"):
        return "核显"
    if k in ("无", "NONE", "无独显"):
        return "无显卡"
    if k in ("独显", "独立显卡", "DISCRETE"):
        return "独显"
    # 展示时把 RTX5060 还原成 RTX 5060（好读）
    k = re.sub(r"^(RTX|GTX|RX)(\d)", r"\1 \2", k)
    return k


def _fmt(o, full=False):
    bits = [o.get("name") or ""]
    if o.get("price"):
        bits.append("¥%g" % o["price"])
    cn = {"thin": "轻薄本", "gaming": "游戏本",
          "desktop": "台式整机", "upgrade": "升级件"}.get(o.get("cat") or "")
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
            ex.append("优点：" + "；".join(o["pros"])[:140])
        if o.get("cons"):
            ex.append("缺点：" + "；".join(o["cons"])[:140])
        if o.get("caution"):
            ex.append("要提醒：" + str(o["caution"])[:110])
        if o.get("brand"):
            ex.append("品牌：" + str(o["brand"]))
        if o.get("ports"):
            ex.append("接口：" + "、".join(o["ports"])[:100])
        if o.get("warrantyYears"):
            ex.append("质保：%s 年" % o["warrantyYears"])
        if ex:
            line += "\n    " + " | ".join(ex)
    return line


# ══════════════════════════════════════════════════════════════════
# 工具实现：全部走标签索引
# ══════════════════════════════════════════════════════════════════

def t_search_models(cat=None, budget=None, keyword=None, limit=15):
    idx = _build_index()
    pool = idx["pool"]

    # 从索引里取子集（毫秒级）
    cand = pool
    if cat and cat in idx["cat"]:
        cand = idx["cat"][cat]
    elif cat:
        cand = []

    if budget:
        try:
            b = float(budget)
            cand = [o for o in cand if (o.get("price") or 9e9) <= b]
        except Exception:
            pass

    if keyword:
        kw = str(keyword).lower().replace(" ", "")
        hit = []
        for o in cand:
            blob = ((o.get("name") or "") + (o.get("spec") or "")
                    + (o.get("brand") or "") + (o.get("gpuModel") or "")
                    + (o.get("chip") or "")).lower().replace(" ", "")
            if kw in blob:
                hit.append(o)
        if hit:
            cand = hit

    if not cand:
        cond = []
        if cat:
            cond.append({"thin": "轻薄本", "gaming": "游戏本",
                         "desktop": "台式整机"}.get(cat, cat))
        if budget:
            cond.append("¥%g 以内" % budget)
        if keyword:
            cond.append(keyword)
        return "库里没有符合条件的机型（%s）。" % "、".join(cond) if cond \
            else "库里没有符合条件的机型。"

    cand = sorted(cand, key=lambda o: o.get("price") or 9e9)
    n = max(1, min(int(limit or 15), 40))
    return ("共 %d 台（按价格升序），前 %d 台：\n%s"
            % (len(cand), min(n, len(cand)),
               "\n".join(_fmt(o) for o in cand[:n])))


def t_list_parts(kind):
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(here, "..", "..", "data", "parts.json")
        data = json.load(open(p, encoding="utf-8"))
    except Exception:
        return "配件数据读取失败。"
    node = data.get(kind) or {}
    items = node.get("items") or []
    if not items:
        return "没有 %s 这类配件。" % kind
    label = (node or {}).get("label") or kind
    lines = ["%s（%d 个）：型号 | 价格 | 链接" % (label, len(items))]
    for x in items:
        pr = x.get("price")
        lines.append("  %s | %s | %s"
                     % (x.get("name") or "",
                        ("¥%g" % pr) if pr else "-",
                        x.get("url") or ""))
    return "\n".join(lines)


def t_get_model(name):
    if not name:
        return "需要机型名称。"
    idx = _build_index()
    kw = str(name).lower().strip()

    # ① 精确
    o = idx["byname"].get(kw)
    if o:
        return _fmt(o, full=True)

    # ② 包含
    hits = [v for k, v in idx["byname"].items() if kw in k]
    if not hits:
        # ③ 去掉规格括号再试
        k2 = re.sub(r"[（(].*?[)）]", "", kw).strip()
        if k2:
            hits = [v for k, v in idx["byname"].items() if k2 in k]
    if not hits:
        # ④ 分词共现：「小新16」→ tokens=[小新, 16]，去匹配「小新 Pro 16」
        # ⚠️ 还要在中英文边界切——「小新16」没空格，
        #    只按空格切得到一个 token，匹配不到「小新 Pro 16」
        _kw2 = re.sub(r"([\u4e00-\u9fff])([0-9A-Za-z])", r"\1 \2", kw)
        _kw2 = re.sub(r"([0-9A-Za-z])([\u4e00-\u9fff])", r"\1 \2", _kw2)
        toks = [x for x in re.split(r"[\s\-_/]+", _kw2) if x]
        if len(toks) >= 2:
            hits = [v for k, v in idx["byname"].items()
                    if all(t in k for t in toks)]
    if not hits:
        return "库里没有叫「%s」的机型。" % name
    if len(hits) > 5:
        return ("「%s」匹配到 %d 台，请更具体：\n%s"
                % (name, len(hits),
                   "\n".join("- " + (x.get("name") or "") for x in hits[:8])))
    return "\n\n".join(_fmt(x, full=True) for x in hits[:5])


def t_stats(field, keyword=None):
    """统计。全部走标签索引，不解析文本。"""
    idx = _build_index()
    pool = idx["pool"]

    if keyword:
        kw = str(keyword).lower().replace(" ", "")
        pool = [o for o in pool
                if kw in ((o.get("name") or "") + (o.get("spec") or "")
                          + (o.get("brand") or "")
                          + (o.get("gpuModel") or "")
                          + (o.get("chip") or "")).lower().replace(" ", "")]
        if not pool:
            return "库里没有「%s」相关的机型。" % keyword

    if field == "price":
        ps = sorted(o["price"] for o in pool if o.get("price"))
        if not ps:
            return "没有价格数据。"
        return ("%d 台有价格：¥%g 到 ¥%g，中位数 ¥%g"
                % (len(ps), ps[0], ps[-1], ps[len(ps) // 2]))

    if field == "brand":
        if keyword:
            lines = ["库里 %s 共 %d 台：" % (keyword, len(pool))]
            for o in sorted(pool, key=lambda x: x.get("price") or 9e9)[:30]:
                lines.append("- " + _fmt(o))
            if len(pool) > 30:
                lines.append("...还有 %d 台" % (len(pool) - 30))
            return "\n".join(lines)
        out = ["%d 台的品牌分布：" % len(pool)]
        for b, xs in sorted(idx["brand"].items(), key=lambda kv: -len(kv[1]))[:15]:
            out.append("- %s %d 台" % (b, len(xs)))
        return "\n".join(out)

    if field == "cat":
        cn = {"thin": "轻薄本", "gaming": "游戏本",
              "desktop": "台式整机", "upgrade": "升级件"}
        out = ["%d 台的品类分布：" % len(pool)]
        for c, xs in sorted(idx["cat"].items(), key=lambda kv: -len(kv[1])):
            out.append("- %s %d 台" % (cn.get(c, c), len(xs)))
        return "\n".join(out)

    # gpu / cpu：直接读字段
    key = "gpu" if field == "gpu" else "cpu"
    src = {}
    for o in pool:
        if field == "gpu":
            v = _norm_gpu(o.get("gpuModel"))
        else:
            v = re.sub(r"\s+", " ", str(o.get("chip") or "")).strip()
        if v:
            src.setdefault(v, 0)
            src[v] += 1
    if not src:
        return "这个字段没有数据。"
    label = "显卡" if field == "gpu" else "CPU"
    out = ["%d 台的%s分布（前 15）：" % (len(pool), label)]
    for k, n in sorted(src.items(), key=lambda kv: -kv[1])[:15]:
        out.append("- %s %d 台" % (k, n))
    return "\n".join(out)


TOOL_IMPL = {
    "search_models": t_search_models,
    "list_parts": t_list_parts,
    "get_model": t_get_model,
    "stats": t_stats,
}


# ══════════════════════════════════════════════════════════════════
# 工具定义
# ══════════════════════════════════════════════════════════════════

TOOLS = [
    {"type": "function", "function": {
        "name": "search_models",
        "description": "在机型库里搜索笔记本/台式整机。可按品类、预算上限、关键词筛选。",
        "parameters": {"type": "object", "properties": {
            "cat": {"type": "string", "enum": ["thin", "gaming", "desktop"],
                    "description": "品类：thin=轻薄本 gaming=游戏本。**库里没有台式整机**（台式要自己挑配件装）。不确定就不传"},
            "budget": {"type": "integer",
                       "description": "预算上限（元）。用户说「5千」就传 5000。没提就不传"},
            "keyword": {"type": "string",
                        "description": "关键词：品牌（联想/华硕）、显卡（RTX5060）、型号片段"},
            "limit": {"type": "integer", "description": "最多返回几台，默认 15"},
        }}}},
    {"type": "function", "function": {
        "name": "list_parts",
        "description": "列出台式机配件（显卡/CPU/内存/固态/主板/电源/机箱/散热）的型号和价格。",
        "parameters": {"type": "object", "properties": {
            "kind": {"type": "string",
                     "enum": ["gpu", "cpu", "ram", "ssd", "storage",
                              "motherboard", "psu", "case", "cooler"],
                     "description": "配件类别。显卡=gpu CPU=cpu 内存=ram 固态=ssd"},
        }, "required": ["kind"]}}},
    {"type": "function", "function": {
        "name": "get_model",
        "description": "取某台机型的完整参数（屏幕、重量、接口、优缺点、质保、链接）。问某台细节时用。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string",
                     "description": "机型名称或片段，如「小新16」「天选6 Pro」"},
        }, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "stats",
        "description": "统计。例如「库里有哪些显卡」「联想有多少台」「平均价格」「32G 的有几台」。",
        "parameters": {"type": "object", "properties": {
            "field": {"type": "string",
                      "enum": ["gpu", "cpu", "brand", "cat", "price"],
                      "description": "统计哪个字段"},
            "keyword": {"type": "string",
                        "description": "筛某个规格或品牌，如 RTX5060 / 联想 / 32G"},
        }, "required": ["field"]}}},
]

SYS = """你是电脑选机助手。用户说「库里」「库内」指我们自己的机型数据库。

## ⚠️ 先知道一件事：库里只有笔记本

机型库里 **228 台全是笔记本**（轻薄本 111 + 游戏本 117），
**没有台式整机**。台式要自己挑配件装，配件在 list_parts 里。

所以：
- 用户没说台式 → **不要主动去查 desktop**，直接按笔记本给
- 用户说要台式 → 告诉他库里没有现成的，但可以用 list_parts 给他配件自己装
- 用户没说品类 → 按笔记本给，或者问一句

## 你有工具，需要数据就调

- `search_models` —— 按品类/预算/关键词找机型
- `list_parts` —— 列台式机配件（显卡/CPU/内存/固态/主板/电源/机箱/散热）
- `get_model` —— 取某台的完整参数
- `stats` —— 统计（某字段分布、某规格几台、价格区间）

用户问什么就查什么，查完用查到的数据回答。

## 查不到怎么办

工具说「没有」就是库里真没有。直接告诉用户，说清差在哪：
   「库里没有 MacBook」
   「8000 以内没有 RTX5070，最便宜的 ¥9188」
不要拿相近的替代，不要用"一般情况""通常"糊过去。

## 诚信底线

1. 只用工具返回的数字。不估算、不推算、不加减乘除。
   - 不说"贵了 800"、"强 20%"
   - 没有保修年限 → 不说"保修 3 年"
   - 没有帧数/跑分 → 不说"能跑 60 帧""够用不卡""轻松带得动"
2. 没数据就说没数据，顺便指条路（"这个得看厂商页面"）。
3. 别编机型。数据里没有的直接说没有。
4. 说人话。不要念参数表，不要每句同一个开头，
   不要套"结论+理由+提醒"三段式。就像给同学推荐那样。
5. 用户说笔记本就别推台式，反之亦然。
   **用户没说品类时，不要自己定为台式机**——台式走装机，选择少很多。
   先按笔记本给一台，或者直接问一句「你要笔记本还是台式」。
   用途（写代码/打游戏/剪视频）不能推出品类。

## 数据口径

- 京东价 = 到手价（含国补），不要再加减
- ZOL 价 = 平台标价快照，不含国补，别说成"到手价"
- 标"有评价"的机型有人写过优缺点，可引用
- 没标 = 没人评过，可以说"这台没人写过优缺点，我只报参数"
"""


def _chat(msgs, tools=None, num_predict=500):
    body = {
        "model": MODEL, "messages": msgs, "stream": False,
        "options": {"num_predict": num_predict, "temperature": 0,
                    "num_ctx": NUM_CTX},
    }
    if tools:
        body["tools"] = tools
    d = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        OLLAMA + "/api/chat", data=d,
        headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=240) as r:
        return json.loads(r.read().decode("utf-8"))


def answer(user_text, known=None, asked=None, last_stage=None,
           seen=None, focus=None, verbose=False, history=None):
    """纯模型入口。"""
    import agent as base

    _build_index()   # 预热索引

    msgs = [{"role": "system", "content": SYS}]

    if known:
        bits = []
        if known.get("budget"):
            bits.append("用户提过预算 %s 元" % known["budget"])
        if known.get("_lastFocus"):
            try:
                o = core.get_offer(known["_lastFocus"])
                if o:
                    bits.append("刚才在说「%s」" % o["name"])
            except Exception:
                pass
        if bits:
            msgs.append({"role": "system",
                         "content": "对话上文：" + "；".join(bits)})

    for h in (history or [])[-6:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            msgs.append({"role": h["role"], "content": h["content"]})

    msgs.append({"role": "user", "content": user_text or ""})

    t0 = time.time()
    reply = ""
    tool_log = []

    for _ in range(MAX_ROUNDS):
        try:
            o = _chat(msgs, tools=TOOLS)
        except Exception as e:
            reply = "（模型调用失败：%s）" % str(e)[:80]
            break

        m = o.get("message") or {}
        calls = m.get("tool_calls") or []

        if not calls:
            reply = (m.get("content") or "").strip()
            break

        msgs.append({"role": "assistant", "content": m.get("content") or "",
                     "tool_calls": calls})
        for c in calls:
            fn = c.get("function") or {}
            name = fn.get("name")
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            impl = TOOL_IMPL.get(name)
            ts = time.time()
            if impl:
                try:
                    result = impl(**args)
                except Exception as e:
                    result = "工具执行出错：%s" % str(e)[:80]
            else:
                result = "没有这个工具：%s" % name
            tool_log.append({"tool": name, "args": args,
                             "ms": int((time.time() - ts) * 1000),
                             "result_len": len(str(result))})
            msgs.append({"role": "tool", "content": str(result),
                         "tool_name": name})
    else:
        try:
            o = _chat(msgs)
            reply = ((o.get("message") or {}).get("content") or "").strip()
        except Exception as e:
            reply = "（模型调用失败：%s）" % str(e)[:80]

    if not reply:
        reply = "这个我没查到，换个说法或者告诉我更多条件？"

    try:
        reply = base._linkify_models(reply)
    except Exception:
        pass

    new_known = dict(known or {})
    for t in tool_log:
        a = t.get("args") or {}
        if a.get("budget"):
            new_known["budget"] = a["budget"]
        if a.get("cat"):
            new_known["cat"] = a["cat"]
    try:
        for oo in _IDX.get("pool") or []:
            nm = oo.get("name") or ""
            if len(nm) >= 4 and nm in (reply or ""):
                new_known["_lastFocus"] = oo.get("id")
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
        "tools": tool_log,
        "ms": int((time.time() - t0) * 1000),
    }
