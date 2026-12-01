# -*- coding: utf-8 -*-
"""agent_pure.py —— 纯模型版（干净重写）

## 设计

    ┌─ 数据层 ─────────────────────────────────────────┐
    │ INDEX       倒排索引，启动建一次，之后 0-1ms      │
    │ lookup_*()  纯查询，不含任何判断                  │
    └──────────────────────────────────────────────────┘
    ┌─ 线索层 ─────────────────────────────────────────┐
    │ extract()   从用户话里读出结构化线索              │
    │             budget/cat/brand/part/exclude/...     │
    │             ⚠️ 只读"用户说了什么"，不猜"他想干嘛"  │
    └──────────────────────────────────────────────────┘
    ┌─ 表达层 ─────────────────────────────────────────┐
    │ 纯清单  → 脚本直出（确定数据，不需要模型措辞）    │
    │ 其他    → 预查数据 + 模型自己说                   │
    └──────────────────────────────────────────────────┘

## 三条铁律

1. **模型只说，不改** —— 脚本不重写模型的输出
2. **数据只查，不猜** —— 脚本不判断"用户想干什么"
3. **一处实现** —— 名字匹配、预算识别等只有一份，不再多层套娃

## 历史教训（写在代码里防复发）

· 「RTX5060」的 5060 不是预算 —— 数字前面是字母就跳过
· 「小新16」不在「小新 Pro 16」里 —— 必须 token 化，不能只做子串
· 正则不要嵌套两层 re.sub，容易双重转义（`\\s` → 字面反斜杠+s）
· 推荐类给 20 行数据 → 模型 12 秒且会抄数据行，只给 5 台
· 清单类让模型重抄 → 19 秒，脚本直出 15ms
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
NUM_CTX = int(os.environ.get("WB_NUM_CTX", "8192"))
NUM_PREDICT = int(os.environ.get("WB_NUM_PREDICT", "180"))
NUM_PREDICT_LIST = int(os.environ.get("WB_NUM_PREDICT_LIST", "900"))

# ══════════════════════════════════════════════════════════════════
# 提示词
# ══════════════════════════════════════════════════════════════════

SYS = """你是电脑选机助手。下面「资料」是程序按用户的话查好的真实数据。

## 数据边界

- 机型库全是笔记本（轻薄本 + 游戏本）
- 台式机是拼装的，资料给的是配件清单（显卡/CPU/内存/固态…）

## 怎么回答

**推荐**：挑一台。**必须写成 markdown 链接**，格式：
[机型名](资料里的url) + 一两句为什么适合 + 一句要注意的。总共 2-3 句。

⚠️ **凡是提到的机型，每一台都要带链接**（包括顺手提的备选）。
只给第一台带链接、后面的不带，用户点不了，等于没说完。

**清单**：资料给几条就列几条，格式 `名字 ¥价格 链接`。

**问细节**：只答这一台，数据里没有就说没有。

**闲聊**（"你好""太贵了"）：正常回一句，别硬塞推荐。

## 绝对不能做的

1. **不许把资料原样抄出来**。`名字 | ¥价 | 品类 | 配置 | 链接`
   这种竖线格式是给你看的，不是给用户看的。要用自己的话讲。
2. **不许说推理过程**。不要写"用户说了X，所以我该Y""注：..."。
   直接给结论。
3. **不许只报数量**。用户要清单时，"38 个，都在资料里"是错的，
   要列出来。
4. **只用资料里的数字**。不估算、不推算、不加减。
   不说"贵了 800""强 20%"。
5. **没有的数据就说没有**。没保修年限不说几年，没帧数不说"能跑 60 帧"。
6. **别编机型**。资料里没 MacBook/ROG/XPS 就说库里没有。
7. 用户说笔记本就别推台式，反之亦然。
8. **所有链接必须写成 [名字](url) 格式**，不许直接贴裸 url。
   裸 url 在页面上点不了。**包括你自己写的表格里的链接也要用这个格式**。

## 口径

京东价=到手价(含国补)，不要再加减 | ZOL价=平台标价，不说成"到手价"
"""


# ══════════════════════════════════════════════════════════════════
# 数据层：倒排索引
# ══════════════════════════════════════════════════════════════════

CAT_CN = {"thin": "轻薄本", "gaming": "游戏本",
          "desktop": "台式整机", "upgrade": "升级件",
          # 「笔记本」是泛称：池子里全是笔记本，等于不限品类。
          # idx["cat"] 里没有这个 key，gather 的 .get(cat, pool) 自然退回全池。
          "laptop": "笔记本"}

# 配件类别词（用于判断"用户问的是哪类配件"）
PART_WORDS = {
    "gpu": ("显卡", "gpu", "显存"),
    "cpu": ("cpu", "处理器"),
    "ram": ("内存",),
    "ssd": ("固态", "ssd"),
    "storage": ("硬盘", "机械硬盘"),
    "motherboard": ("主板",),
    "psu": ("电源",),
    "case": ("机箱",),
    "cooler": ("散热", "水冷", "风冷"),
}

# 品牌词（含系列名）
BRANDS = ("联想", "华硕", "惠普", "戴尔", "华为", "荣耀", "小米", "神舟",
          "雷神", "宏碁", "微星", "机械革命", "七彩虹", "微软", "东芝",
          "ThinkPad", "ThinkBook", "拯救者", "天选", "小新", "无界",
          "极光", "暗影精灵", "战66", "MateBook", "MagicBook", "无畏")

_IDX = {}


def norm_gpu(v):
    """显卡名归一化。库里 RTX5060 / RTX 5060 / 核显 / 集显 混着。"""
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


def tokenize(text):
    """统一分词：中英文边界、空格、连字符。

    全文件只有这一处分词实现 —— 之前散在三个地方，其中一个还写错了。
    """
    t = re.sub(r"([\u4e00-\u9fff])([0-9A-Za-z])", r"\1 \2", (text or "").lower())
    t = re.sub(r"([0-9A-Za-z])([\u4e00-\u9fff])", r"\1 \2", t)
    return [x for x in re.split(r"[\s\-_/、，,]+", t) if x]


def build_index():
    if _IDX.get("ready"):
        return _IDX
    try:
        pool = core.pool_offers()
    except Exception:
        pool = []

    _IDX.update({"pool": pool, "gpu": {}, "cpu": {}, "brand": {},
                 "cat": {}, "byname": {}, "auto": {}})

    for o in pool:
        nm = (o.get("name") or "").strip()
        if not nm:
            continue

        g = norm_gpu(o.get("gpuModel"))
        if g:
            _IDX["gpu"].setdefault(g, []).append(o)

        c = re.sub(r"\s+", " ", str(o.get("chip") or "")).strip()
        if c:
            _IDX["cpu"].setdefault(c, []).append(o)

        _IDX["brand"].setdefault(o.get("brand") or "未知", []).append(o)

        ct = o.get("cat") or ""
        if ct:
            _IDX["cat"].setdefault(ct, []).append(o)

        # 名字索引：原形 + 去空格 + 去品牌前缀
        nml = nm.lower()
        for k in {nml, nml.replace(" ", "")}:
            _IDX["byname"][k] = o
        nb = nml.replace(" ", "")
        for p in BRANDS:
            if nb.startswith(p.lower()) and len(nb) > len(p):
                _IDX["byname"].setdefault(nb[len(p):], o)

    _IDX["ready"] = True
    return _IDX


def fmt_offer(o, full=False):
    """一台机器 → 一行。full=True 附带优缺点/接口/质保。"""
    bits = [o.get("name") or ""]
    if o.get("price"):
        bits.append("¥%g" % o["price"])
    if CAT_CN.get(o.get("cat") or ""):
        bits.append(CAT_CN[o["cat"]])
    if o.get("spec"):
        bits.append(o["spec"])
    # 🔴 2026-12-01：**走 core.effective_weight()，不要裸读 weightKg**。
    #    裸读会让「只有评价里写了重量、结构化字段为空」的机器
    #    显示不出重量（实测库里 6 台）。core 那边已经做了
    #    「结构化字段优先、文本兜底」，这里再判一遍就是判据漂移
    #    （test_weight 的 W8 专抓这个，历史复现过 9 次）。
    _w = core.effective_weight(o)
    if _w:
        bits.append("%.2fkg" % _w)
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
        if o.get("ports"):
            ex.append("接口：" + "、".join(o["ports"])[:90])
        if o.get("warrantyYears"):
            ex.append("质保：%s 年" % o["warrantyYears"])
        if ex:
            line += "\n    " + " | ".join(ex)
    return line


def lookup_by_name(text, limit=8):
    """按名字找机型。token 评分，一处实现。"""
    idx = build_index()
    kws = tokenize(text)
    kwn = re.sub(r"\s+", "", (text or "").lower())
    if not kws:
        return []

    scored = []
    for o in idx["pool"]:
        nm = (o.get("name") or "").lower().replace(" ", "")
        if kwn and kwn in nm:
            scored.append((len(kws) + 2, o))
            continue
        blob = ((o.get("name") or "") + (o.get("spec") or "")
                + (o.get("brand") or "") + (o.get("gpuModel") or "")
                + (o.get("chip") or "")).lower().replace(" ", "")
        if kwn and kwn in blob:
            scored.append((len(kws) + 1, o))
            continue
        ns = sum(1 for t in kws if t in nm)
        if len(kws) >= 2 and ns == len(kws):
            scored.append((ns, o))
        elif len(kws) >= 3 and ns >= len(kws) - 1:
            scored.append((ns - 1, o))

    scored.sort(key=lambda x: (-x[0], x[1].get("price") or 9e9))
    return [o for _s, o in scored[:limit]]


def lookup_parts(kind, limit=None):
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(here, "..", "..", "data", "parts.json")
        data = json.load(open(p, encoding="utf-8"))
    except Exception:
        return [], ""
    node = data.get(kind) or {}
    items = [x for x in (node.get("items") or []) if x.get("url")]
    return items[:limit] if limit else items, (node.get("label") or kind)


# ══════════════════════════════════════════════════════════════════
# 线索层：只读"用户说了什么"
# ══════════════════════════════════════════════════════════════════

def extract(text, known=None):
    """从用户话里读结构化线索。

    ⚠️ 这里只读**用户明确说了什么**，不猜"他想干什么"。
       "想干什么"由模型判断。
    """
    t = text or ""
    tl = t.lower()
    kn = known or {}

    cl = {"budget": None, "cat": None, "brand": None, "part": None,
          "exclude": [], "want_list": False, "want_link": False,
          "topic": None, "is_detail": False}

    # ── 这轮是不是在「接着说上一轮那批」──
    # 🔴 2026-12-01：品牌/配件**不能无条件继承**。
    #    反例：「查看联想电脑」→「推荐一台打游戏的」，
    #    无条件继承 brand=联想 就把用户没说过的条件硬塞进去了。
    #    只有出现指代/延续词时才接上一轮，其余情况按用户这轮说的算。
    _ref = bool(re.search(r"他们|它们|这些|那些|这台|那台|这款|那款|上面|刚才|"
                          r"继续|接着|还有|其余|其他|别的|剩下的|再列|再看|"
                          r"详细|具体|全部|所有", t))

    # ── 预算：数字前面是字母就跳过（RTX5060 的 5060 不是预算）──
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*[wW万]", t):
        cl["budget"] = int(float(m.group(1)) * 10000)
        break
    if not cl["budget"]:
        for m in re.finditer(r"(\d{3,6})", t):
            st = m.start()
            # _CJK_ISALPHA
            # 🔴 2026-12-01：**中文的 isalpha() 也是 True**（「算」→ True）。
            #    原来只判 isalpha()，导致「预算7000」的 7000 被当成型号数字跳过
            #    → budget=None → 预查只给库概况 → 模型瞎推 → 编出「小米 14 Pro」。
            #    只排除 ASCII 字母（RTX5060 的 X）。
            if st > 0:
                _pv = t[st - 1]
                if _pv.isascii() and _pv.isalpha():
                    continue
            v = int(m.group(1))
            if 500 <= v <= 100000:
                cl["budget"] = v
                break
    if not cl["budget"]:
        for m in re.finditer(r"([一二三四五六七八九]|十)\s*万", t):
            cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                  "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
            cl["budget"] = cn[m.group(1)] * 10000
            break
    if not cl["budget"]:
        cl["budget"] = kn.get("budget")

    # ── 品类 ──
    # 🔴 2026-12-01：**「笔记本 / 台式机」这种明确的品类词，原先一个都没匹配上。**
    #    实测「笔记本」单独一句 → cat=None → 数据块只剩「库概况」→
    #    模型不知道该说什么，开始输出推理过程（reason_leak 的主要来源）。
    #    这里只读「用户明确说了是哪种」，不推断用途（推断归下面「按用途」那档）。
    if re.search(r"台式|装机|组装|主机|塔式", tl):
        cl["cat"] = "desktop"
    elif re.search(r"笔记本|轻薄本|游戏本|笔电|本子", tl):
        # 泛称「笔记本」→ 池子里全是笔记本，等于不限，留给下面按用途细分
        _up = re.search(r"游戏本|打游戏|打3a|3a|网游|吃鸡|永劫|原神|lol|"
                        r"电竞|剪视频|渲染|建模", tl)
        _dn = re.search(r"轻薄本|办公|上课|写代码|编程|出差|通勤|便携|"
                        r"带着走|带出门|续航|轻一点|轻便", tl)
        if _up:
            cl["cat"] = "gaming"
        elif _dn:
            cl["cat"] = "thin"
        else:
            cl["cat"] = "laptop"
    if not cl["cat"]:
        # 只说用途、没说品类 → 按用途推断（原来这一档就够用，保留）
        if re.search(r"游戏本|打游戏|打3a|3a|网游|吃鸡|永劫|原神|lol|电竞", tl):
            cl["cat"] = "gaming"
        elif re.search(r"轻薄本|办公|上课|写代码|编程|出差|通勤|便携|"
                       r"带着走|带出门|续航|轻一点|轻便", tl):
            cl["cat"] = "thin"
    if not cl["cat"] and kn.get("cat"):
        cl["cat"] = kn["cat"]

    # ── 品牌/系列 ──
    for b in BRANDS:
        if b.lower() in tl:
            m = re.search(re.escape(b.lower()) + r"[\s-]*([0-9a-z][0-9a-z ]{0,14})",
                          tl)
            if m:
                suf = re.split(r"[\u4e00-\u9fff]", m.group(1))[0].strip()
                cl["brand"] = b + suf if suf else b
            else:
                cl["brand"] = b
            break
    # 🔴 2026-12-01：**品牌要能继承**。
    #    实测 11-30 16:05 那次：
    #      「查看全部的联想电脑，详细数据也列出来」→ brand=联想 ✓
    #      「我要看他们的详细数据」               → brand=None ✗
    #    第二轮整个数据块只剩「库概况」，模型没事可干就开始输出推理。
    #    「他们的」这种指代没有任何词能单独匹配上，唯一能接的是上一轮的槽位。
    if not cl["brand"] and _ref:
        cl["brand"] = kn.get("brand")

    # ── 配件 ──
    for kind, words in PART_WORDS.items():
        if any(w in tl for w in words):
            cl["part"] = kind
            cl["topic"] = PART_WORDS[kind][0]
            break
    # 🔴 2026-12-01：**配件类别要能继承**。
    #    实测 11-30 16:14 那次：
    #      「列举出笔记本配置里，所有的显卡配置有哪些」→ part=gpu，只给分布
    #      「我要看他们的详细数据」                    → part=None ✗ 数据块变库概况
    #    「他们的」指的就是上一轮那批显卡，继承下来才能接着查。
    if not cl["part"] and _ref and kn.get("part"):
        cl["part"] = kn["part"]
        cl["topic"] = PART_WORDS[cl["part"]][0]
        # 🔴 继承来的配件 ≠ 用户这轮要配件。
        #    「我要看他们的详细数据」：上一轮问的是库里机型的显卡分布，
        #    「他们」指那批**机型**，不是配件库里的显卡。
        #    继承只用来接住话题，不能让 gather 改去查配件库。
        cl["_partInh"] = True

    # ── 排除条件：「不要amd」「不要联想」──
    if re.search(r"不要\s*amd|不要锐龙|不要\s*ryzen|不要红厂", tl):
        cl["exclude"].append("amd")
    if re.search(r"不要\s*intel|不要酷睿|不要英特尔", tl):
        cl["exclude"].append("intel")
    if re.search(r"不要\s*nvidia|不要英伟达", tl):
        cl["exclude"].append("nvidia")
    for b in BRANDS:
        if re.search(r"不要\s*" + re.escape(b), t):
            cl["exclude"].append(b)
    if kn.get("_exclude"):
        cl["exclude"] = list(set(cl["exclude"] + kn["_exclude"]))

    # ── 要清单 / 要链接 ──
    # 清单意图：“列 X”“X 有哪些”“所有 X”
    #   ⚠️ 不能只看动词——「库里联想的机型」没有“列出”，
    #   但它明显是要清单（否则为什么都不说就要列）。
    cl["want_list"] = bool(re.search(
        r"所有|全部|列出|列举|都有什么|都有哪些|有哪些|清单|几台|多少台|分布|统计|"
        # 🔴 2026-12-01：**「详细数据」也是要清单**。
        #    实测 11-30 16:17「我要看他们的详细数据」：
        #    数据块已经是 216 台的完整表格，但这个词不在词表里 →
        #    want_list=False → 不当清单 → 交给模型重抄 →
        #    模型开始输出「「详细数据」是指…所以我要…」的推理过程。
        #    这类请求是纯数据罗列，按交接文档第 5 条应脚本直出。
        r"详细数据|详细参数|具体参数|配置单|配置\s*$|"
        r"(机型|型号|机器|产品)\s*$",
        t))
    if re.search(r"推荐|买个|买什么|选个|怎么选|哪个好|介绍", t):
        cl["want_list"] = False    # 推荐语气 → 不是要清单
    cl["want_link"] = bool(re.search(r"链接|网址|url|地址", tl, re.I))

    # ── 问细节（多重/保修/屏幕/散热/接口/能加）──
    cl["is_detail"] = bool(re.search(
        r"多重|重量|保修|质保|屏幕|分辨率|色域|散热|接口|电池|续航|"
        r"能加|能换|能扩|怎么样|好不好", t))

    # ── 上一轮话题（供「链接发出来」继承）──
    if not cl["topic"]:
        cl["topic"] = kn.get("_lastTopic")

    return cl


def banned(o, exclude):
    """这台是否命中用户的排除条件。"""
    if not exclude:
        return False
    blob = ((o.get("name") or "") + (o.get("spec") or "")
            + (o.get("chip") or "") + (o.get("brand") or "")
            + str(o.get("gpuModel") or "")).lower()
    for e in exclude:
        if e == "amd" and re.search(r"amd|ryzen|锐龙|radeon", blob):
            return True
        if e == "intel" and re.search(r"intel|酷睿|英特尔|core i", blob):
            return True
        if e == "nvidia" and re.search(r"nvidia|rtx|gtx|geforce", blob):
            return True
        if e not in ("amd", "intel", "nvidia") and e.lower() in blob:
            return True
    return False


# ══════════════════════════════════════════════════════════════════
# 预查：按线索取数据（不判断意图，只准备素材）
# ══════════════════════════════════════════════════════════════════

def gather(cl):
    """返回 (数据块列表, 是否纯清单)。"""
    idx = build_index()
    pool = idx["pool"]
    blocks = []
    rows = []          # 纯清单行（用于脚本直出）
    li = cl["budget"] and cl["want_list"]   # 要清单时给更多行
    max_rows = 40 if cl["want_list"] else (8 if cl["is_detail"] else 5)

    # ── 台式 + 配件词 → 配件清单 ──
    # _partInh：配件类型是从上一轮继承来的，只用来接住话题，
    #           不当作"这轮要配件库"，否则「他们的详细数据」会跳去查配件表。
    desk_part = bool(re.search(r"台式|装机|配件|组装|主机",
                              cl.get("_text") or "")) and cl["part"]
    if cl["part"] and not cl.get("_partInh") and (
            desk_part or not re.search(
                r"笔记本|轻薄本|游戏本", cl.get("_text") or "")):
        items, label = lookup_parts(cl["part"], None if cl["want_list"] else 40)
        if items:
            # _MD_TABLE
            # markdown 表格：前端 renderMd 只认 `| 表头 |` + `|---|`，
            # 链接必须是 `[文字](url)` 才会渲染成可点击的 <a>
            blocks.append("## %s配件（%d 个）" % (label, len(items)))
            blocks.append("| 型号 | 参考价 |")
            blocks.append("|---|---|")
            for x in items:
                pr = x.get("price")
                nm = (x.get("name") or "").replace("|", "/")
                u = x.get("url") or ""
                ln = "| [%s](%s) | %s |" % (nm, u,
                                            ("¥%g" % pr) if pr else "-")
                blocks.append(ln)
                rows.append(ln)

    # ── 按名字问（有品牌/型号词）──
    elif cl["brand"]:
        hit = lookup_by_name(cl["brand"], 40)
        # 🔴 2026-12-01：**品牌 + 继承来的配件 → 缩小到带该配件的机型**。
        #    实测 11-30 16:05：
        #      「查看全部的联想电脑，详细数据也列出来」→ 联想 40 台 ✓
        #      「我要看他们的详细数据」→ 还是那 40 台，但用户想看的
        #        是这些机器**具体配什么显卡**（上一轮就在问显卡）。
        #    这里只按数据筛，不改写模型输出。
        _pkw = {"gpu": r"rtx|gtx|rx\s*\d|radeon|geforce|arc|核显|集显|独显"}
        if cl.get("_partInh") and cl["part"] in _pkw:
            _sub = [o for o in hit
                    if re.search(_pkw[cl["part"]],
                                 ((o.get("spec") or "")
                                  + str(o.get("gpuModel") or "")).lower())]
            if _sub:
                hit = _sub
        if cl["budget"]:
            hit = [o for o in hit if (o.get("price") or 9e9) <= cl["budget"]]
        hit = [o for o in hit if not banned(o, cl["exclude"])]
        if hit:
            blocks.append("## 「%s」相关机型（%d 台）" % (cl["brand"], len(hit)))
            # 清单类用表格；追问细节（多重/保修）才用整行文本
            if cl["want_list"] and not cl["is_detail"]:
                blocks.append("| 机型 | 到手价 | 配置 |")
                blocks.append("|---|---|---|")
                for o in hit[:max_rows]:
                    nm = (o.get("name") or "").replace("|", "/")
                    u = o.get("url") or ""
                    pr = o.get("price")
                    sp = (o.get("spec") or "")[:44].replace("|", "/")
                    cell = "[%s](%s)" % (nm, u) if u else nm
                    ln = "| %s | %s | %s |" % (
                        cell, ("¥%g" % pr) if pr else "-", sp or "-")
                    blocks.append(ln)
                    rows.append(ln)
            else:
                for o in hit[:max_rows]:
                    ln = fmt_offer(o, full=cl["is_detail"] and len(hit) <= 3)
                    blocks.append(ln)
                    rows.append(ln)
            if len(hit) > max_rows:
                blocks.append("...还有 %d 台" % (len(hit) - max_rows))

    # ── 继承来的配件 → 上一轮那批机型（「他们的详细数据」）──
    #    B 序列走这里：上一轮「库里机型的显卡配置有哪些」只给了分布，
    #    这轮「他们的详细数据」= 要看这些机型各自配什么显卡。
    elif cl["part"] and cl.get("_partInh"):
        if cl["part"] == "gpu":
            hit = [o for o in pool if norm_gpu(o.get("gpuModel"))]
        else:
            hit = list(pool)
        if cl["cat"] and cl["cat"] != "laptop":
            hit = [o for o in hit if (o.get("cat") or "") == cl["cat"]]
        if cl["budget"]:
            hit = [o for o in hit if (o.get("price") or 9e9) <= cl["budget"]]
        hit = [o for o in hit if not banned(o, cl["exclude"])]
        hit.sort(key=lambda o: o.get("price") or 9e9)
        if hit:
            blocks.append("## 带%s的机型（%d 台，接着上一轮）"
                          % (PART_WORDS[cl["part"]][0], len(hit)))
            blocks.append("| 机型 | 到手价 | 配置 |")
            blocks.append("|---|---|---|")
            for o in hit[:max_rows]:
                nm = (o.get("name") or "").replace("|", "/")
                u = o.get("url") or ""
                pr = o.get("price")
                sp = (o.get("spec") or "")[:44].replace("|", "/")
                cell = "[%s](%s)" % (nm, u) if u else nm
                ln = "| %s | %s | %s |" % (
                    cell, ("¥%g" % pr) if pr else "-", sp or "-")
                blocks.append(ln)
                rows.append(ln)
            if len(hit) > max_rows:
                blocks.append("...还有 %d 台" % (len(hit) - max_rows))

    # ── 按品类/预算问 ──
    # 🔴 2026-12-01：`cat=="laptop"` 是全池，没有筛选意义。
    #    用户这轮明确点了配件（「所有的显卡配置有哪些」+ 笔记本）时，
    #    不能让泛称品类抢走分支 —— 否则 227 台机型全列，把他要的
    #    显卡分布挤掉了（实测回归）。这种情况交给下面的「问统计」。
    elif (cl["cat"] and not (cl["cat"] == "laptop" and cl["part"])) \
            or cl["budget"]:
        cand = idx["cat"].get(cl["cat"], pool) if cl["cat"] else pool
        if cl["budget"]:
            cand = [o for o in cand if (o.get("price") or 9e9) <= cl["budget"]]
        cand = [o for o in cand if not banned(o, cl["exclude"])]
        cand.sort(key=lambda o: o.get("price") or 9e9)
        cond = []
        if cl["cat"]:
            cond.append(CAT_CN.get(cl["cat"], cl["cat"]))
        if cl["budget"]:
            cond.append("¥%g 以内" % cl["budget"])
        if cl["exclude"]:
            cond.append("已排除 " + "、".join(cl["exclude"]))
        if cand:
            blocks.append("## %s（%d 台）" % ("、".join(cond), len(cand)))
            if cl["want_list"]:
                blocks.append("| 机型 | 到手价 | 配置 |")
                blocks.append("|---|---|---|")
                for o in cand[:max_rows]:
                    nm = (o.get("name") or "").replace("|", "/")
                    u = o.get("url") or ""
                    pr = o.get("price")
                    sp = (o.get("spec") or "")[:44].replace("|", "/")
                    cell = "[%s](%s)" % (nm, u) if u else nm
                    ln = "| %s | %s | %s |" % (
                        cell, ("¥%g" % pr) if pr else "-", sp or "-")
                    blocks.append(ln)
                    rows.append(ln)
            else:
                for o in cand[:max_rows]:
                    ln = fmt_offer(o)
                    blocks.append(ln)
                    rows.append(ln)
            if len(cand) > max_rows:
                blocks.append("...还有 %d 台" % (len(cand) - max_rows))
        else:
            blocks.append("## %s\n库里没有符合条件的机型。"
                          % "、".join(cond))

    # ── 问统计 ──
    elif cl["want_list"] or re.search(
            r"平均|最便宜|最贵|分布|多少台|几台",
            cl.get("_text") or ""):
        t = (cl.get("_text") or "").lower()
        if re.search(r"显卡|gpu", t):
            src = {}
            for o in pool:
                g = norm_gpu(o.get("gpuModel"))
                if g:
                    src[g] = src.get(g, 0) + 1
            blocks.append("## 显卡分布（%d 台机型 + 配件库另算）" % len(pool))
            for k, n in sorted(src.items(), key=lambda kv: -kv[1])[:15]:
                blocks.append("%s %d 台" % (k, n))
        elif re.search(r"品牌", t):
            blocks.append("## 品牌分布")
            for b, xs in sorted(idx["brand"].items(),
                                key=lambda kv: -len(kv[1]))[:15]:
                blocks.append("%s %d 台" % (b, len(xs)))
        elif re.search(r"cpu|处理器", t):
            src = {}
            for o in pool:
                c = re.sub(r"\s+", " ", str(o.get("chip") or "")).strip()
                if c:
                    src[c] = src.get(c, 0) + 1
            blocks.append("## CPU 分布（%d 台）" % len(pool))
            for k, n in sorted(src.items(), key=lambda kv: -kv[1])[:15]:
                blocks.append("%s %d 台" % (k, n))
        else:
            # 具体规格筛选：「RTX5060 有几台」「32G 的有几台」
            _kw = None
            m = re.search(r"(RTX\s*\d{3,4}|GTX\s*\d{3,4}|RX\s*\d{4}|"
                          r"\d{2}\s*G)", cl.get("_text") or "", re.I)
            if m:
                _kw = re.sub(r"\s+", "", m.group(1)).upper()
            if _kw:
                hit = [o for o in pool
                       if _kw in re.sub(r"\s+", "",
                                        ((o.get("name") or "")
                                         + (o.get("spec") or "")
                                         + str(o.get("gpuModel") or "")
                                         + str(o.get("chip") or ""))).upper()]
                if hit:
                    ps = sorted(o.get("price") or 0 for o in hit
                                if o.get("price"))
                    blocks.append("## 带 %s 的机型 %d 台%s"
                                  % (_kw, len(hit),
                                     ("，¥%g 到 ¥%g" % (ps[0], ps[-1]))
                                     if ps else ""))
                    blocks.append("| 机型 | 到手价 | 配置 |")
                    blocks.append("|---|---|---|")
                    for o in sorted(hit, key=lambda x:
                                    x.get("price") or 9e9)[:max_rows]:
                        nm = (o.get("name") or "").replace("|", "/")
                        u = o.get("url") or ""
                        pr = o.get("price")
                        sp = (o.get("spec") or "")[:44].replace("|", "/")
                        cell = "[%s](%s)" % (nm, u) if u else nm
                        ln = "| %s | %s | %s |" % (
                            cell, ("¥%g" % pr) if pr else "-", sp or "-")
                        blocks.append(ln)
                        rows.append(ln)
                else:
                    blocks.append("## 带 %s 的机型\n库里没有。" % _kw)
            else:
                ps = sorted(o["price"] for o in pool if o.get("price"))
                if ps:
                    blocks.append("## 库概况\n%d 台，¥%g 到 ¥%g，中位 ¥%g"
                                  % (len(ps), ps[0], ps[-1],
                                     ps[len(ps) // 2]))

    # ── 要链接但没别的线索：继承上一轮话题 ──
    if not blocks and cl["want_link"]:
        topic = cl.get("topic")
        pk = None
        for k, words in PART_WORDS.items():
            if topic and any(w in (topic or "") for w in words):
                pk = k
                break
        if pk:
            items, label = lookup_parts(pk)
            blocks.append("## %s配件（%d 个）" % (label, len(items)))
            for x in items:
                pr = x.get("price")
                ln = "%s | %s | %s" % (x.get("name") or "",
                                       ("¥%g" % pr) if pr else "-",
                                       x.get("url") or "")
                blocks.append(ln)
                rows.append(ln)
        else:
            blocks.append("## 库里机型的链接（前 30 台）")
            for o in sorted(pool, key=lambda x: x.get("price") or 9e9)[:30]:
                if o.get("url"):
                    ln = "%s | ¥%g | %s" % (o.get("name") or "",
                                            o.get("price") or 0, o["url"])
                    blocks.append(ln)
                    rows.append(ln)

    # ── 兜底：给概况 ──
    if not blocks:
        ps = sorted(o["price"] for o in pool if o.get("price"))
        blocks.append("## 库概况\n机型库 %d 台笔记本（游戏本 %d、轻薄本 %d），"
                      "价格 ¥%g 到 ¥%g。\n台式机是拼装的，配件另算。"
                      % (len(pool),
                         len(idx["cat"].get("gaming") or []),
                         len(idx["cat"].get("thin") or []),
                         ps[0] if ps else 0, ps[-1] if ps else 0))

    # 纯清单判定：用户明确要清单 + 数据全是行
    # 要链接也算要清单（纯数据罗列，不需要模型措辞）
    pure_list = bool((cl["want_list"] or cl["want_link"]) and rows
                     and len(rows) >= 3)
    return blocks, pure_list, rows


# ══════════════════════════════════════════════════════════════════
# 模型调用
# ══════════════════════════════════════════════════════════════════

def call_model(msgs, npred=None):
    body = {"model": MODEL, "messages": msgs, "stream": False,
            "options": {"num_predict": npred or NUM_PREDICT,
                        "temperature": 0, "num_ctx": NUM_CTX}}
    d = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        OLLAMA + "/api/chat", data=d,
        headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=200) as r:
        o = json.loads(r.read().decode("utf-8"))
    return (o.get("message") or {}).get("content") or ""


def _url_whitelist():
    """库里真实存在的 URL 集合。启动建一次。"""
    if _IDX.get("urls"):
        return _IDX["urls"]
    urls = set()
    try:
        for o in build_index()["pool"]:
            u = (o.get("url") or "").strip()
            if u:
                urls.add(u.rstrip("/"))
    except Exception:
        pass
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(here, "..", "..", "data", "parts.json")
        data = json.load(open(p, encoding="utf-8"))
        for node in data.values():
            for x in ((node or {}).get("items") or []):
                u = (x.get("url") or "").strip()
                if u:
                    urls.add(u.rstrip("/"))
    except Exception:
        pass
    _IDX["urls"] = urls
    return urls


def _clean_urls(text):
    """把库里不存在的 URL 降级成纯文本。

    🔴 2026-12-01：**模型会编 URL**（实测编出 item.jd.com/100011111111111）。
    用户点进去 404 —— 比不给链接更糟。

    这不是"改写模型的话"，是防止假链接伤害用户。
    和「不许编数字」同一类：编 URL 也是编。
    """
    if not text or "http" not in text:
        return text

    # 🔴 2026-12-01：**先剪掉被截断的残链**。
    #    生成有 num_predict 上限（推荐类 180 token），实测会正好卡在
    #    URL 中间停下：
    #      「- 联想[小新 Air 14](https://item.jd.com/100389788454.html)
    #        ¥4999 [https://item.jd.com」   ← 断在这里
    #    残链既点不了、又不像话，比不给链接更糟。
    #    这里只删「没有闭合的尾巴」，不改模型说过的完整句子。
    text = re.sub(r"\[[^\]\n]*\]\(https?://[^)\s]*$", "", text)
    text = re.sub(r"\[https?://[^\]\s]*$", "", text)
    text = re.sub(r"(?<!\()https?://\S*$", "", text)
    text = text.rstrip()

    _URL_WHITELIST = _url_whitelist()
    if not _URL_WHITELIST:
        return text

    def _fix(m):
        label, url = m.group(1), m.group(2)
        if url.rstrip("/") in _URL_WHITELIST:
            return m.group(0)
        # 库里没有 → 只留名字，不给链接
        return label

    return re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", _fix, text)


def _strip_phone_models(text):
    """把「小米 14 Pro」这类手机型号降级掉。

    🔴 2026-12-01：**模型会编手机型号**（实测「小米 14 Pro」）。
    库里只有「小米Book Pro」，模型记混了。

    ⚠️ 保守：只拦「品牌 + 纯数字 + Pro/Max/Ultra」这种典型手机命名。
       不动「小新 Pro 16」「天选6 Pro」这类正常笔记本命名。
    """
    if not text:
        return text
    _PHONE = (r"(小米|红米|华为|荣耀|OPPO|vivo|一加|真我|魅族)\s*"
              r"(\d{1,2}|K\d{2}|Note\s*\d{1,2})\s*"
              r"(Pro|Max|Ultra|Plus|青春版|至尊版)?")
    return re.sub(_PHONE, r"\1", text)


def linkify(text):
    """校验 URL + 拦手机型号 + 包 markdown 链接。"""
    text = _strip_phone_models(text)
    text = _clean_urls(text)
    try:
        import agent as _b
        text = _b._linkify_models(text)
    except Exception:
        pass
    # linkify_models 也会自己加链接，再过一遍校验
    return _clean_urls(text)


def warmup():
    try:
        call_model([{"role": "user", "content": "hi"}], npred=5)
        return True
    except Exception:
        return False


# ══════════════════════════════════════════════════════════════════
# 入口
# ══════════════════════════════════════════════════════════════════

def answer(user_text, known=None, asked=None, last_stage=None,
           seen=None, focus=None, verbose=False, history=None):
    t0 = time.time()
    build_index()

    kn = dict(known or {})
    cl = extract(user_text, kn)
    cl["_text"] = user_text or ""

    blocks, pure_list, rows = gather(cl)

    # ── 纯清单：脚本直出 ──
    if pure_list:
        # 整块拼起来（含表头 | 型号 | 价格 | 和分隔行 |---|），
        # 只拼 head + rows 会丢表头，前端就不是表格了。
        reply = "\n".join(blocks)
        nk = dict(kn)
        if cl["topic"]:
            nk["_lastTopic"] = cl["topic"]
        for k in ("budget", "cat"):
            if cl[k]:
                nk[k] = cl[k]
        # 同 answer() 普通分支：brand / part 不存，下一轮就接不上指代
        if cl["brand"]:
            nk["brand"] = cl["brand"]
        if cl["part"]:
            nk["part"] = cl["part"]
        if cl["exclude"]:
            nk["_exclude"] = cl["exclude"]
        return {
            "stage": "pure", "slots": dict(nk), "known": nk,
            "reply": linkify(reply), "focus": nk.get("_lastFocus"),
            "focusName": None, "asked": list(asked or []),
            "seen": list(seen or []), "questions": [], "warnings": [],
            "outside_products": [], "untraceable_numbers": [],
            "fabricated_words": [], "direct": True,
            "ms": int((time.time() - t0) * 1000),
        }

    # ── 其他：模型自己说 ──
    body = "\n".join(blocks)
    ctx = ""
    if kn.get("_lastFocus"):
        try:
            o = core.get_offer(kn["_lastFocus"])
            if o:
                ctx = "## 刚才在说\n%s\n\n" % fmt_offer(o, full=True)
        except Exception:
            pass

    msgs = [
        {"role": "system", "content": SYS},
        {"role": "user", "content": ctx + "## 资料\n" + body
                                    + "\n\n## 用户说\n" + (user_text or "")},
    ]

    npred = NUM_PREDICT_LIST if cl["want_list"] else NUM_PREDICT
    try:
        reply = call_model(msgs, npred=npred).strip()
    except Exception as e:
        reply = "模型调用失败：%s" % str(e)[:80]

    nk = dict(kn)
    if cl["budget"]:
        nk["budget"] = cl["budget"]
    if cl["cat"]:
        nk["cat"] = cl["cat"]
    # 🔴 2026-12-01：**brand / part 也要回写槽位**。
    #    原来只回写 budget/cat/exclude/topic，brand 和 part 查完就丢。
    #    → 下一轮「他们的详细数据」没有任何指代可继承，数据块退回「库概况」。
    #    extract() 里已经有继承逻辑，但源头没存，继承永远是空。
    if cl["brand"]:
        nk["brand"] = cl["brand"]
    if cl["part"]:
        nk["part"] = cl["part"]
    if cl["exclude"]:
        nk["_exclude"] = cl["exclude"]
    if cl["topic"]:
        nk["_lastTopic"] = cl["topic"]
    # 🔴 2026-12-01：**挑回答里最靠前的完整机型名**，不是"任意一个能匹配的"。
    #    实测：回答推了「小新 Pro 16」，但 _lastFocus 记成了另一台，
    #    下一轮「介绍优缺点」给的数据和前面说的不一致（处理器说法不同）。
    try:
        _best = None
        for o in build_index()["pool"]:
            nm = o.get("name") or ""
            if len(nm) < 6:
                continue
            _pos = (reply or "").find(nm)
            if _pos < 0:
                # 去掉规格括号再试（库里名字常带（i7-xxx/16G/...））
                _short = re.sub(r"[（(][^)）]*[)）]", "", nm).strip()
                if len(_short) >= 6:
                    _pos = (reply or "").find(_short)
            if _pos >= 0:
                if _best is None or _pos < _best[0]:
                    _best = (_pos, o)
        if _best:
            nk["_lastFocus"] = _best[1].get("id")
    except Exception:
        pass

    return {
        "stage": "pure", "slots": dict(nk), "known": nk,
        "reply": linkify(reply), "focus": nk.get("_lastFocus"),
        "focusName": None, "asked": list(asked or []),
        "seen": list(seen or []), "questions": [], "warnings": [],
        "outside_products": [], "untraceable_numbers": [],
        "fabricated_words": [], "ms": int((time.time() - t0) * 1000),
    }
