# -*- coding: utf-8 -*-
"""agent_pure.py —— 纯模型版：模型调工具查数据，代码只管查和排版

## 设计（2026-12-01 定稿）

    ┌─ 模型 ───────────────────────────────────────────┐
    │ 读对话历史 → 理解用户要什么 → 自己调工具          │
    │ 「前五台」「这几台」「第二台」都靠历史理解         │
    └──────────────────────────────────────────────────┘
              ↓ tool_calls
    ┌─ 工具层 pure_tools.py ───────────────────────────┐
    │ search_models / get_model / stats / list_parts    │
    │ show_table    ← 模型挑 id，代码渲染表格           │
    │ 纯查询，不含任何意图判断                           │
    └──────────────────────────────────────────────────┘
              ↓
    ┌─ 数据层 ─────────────────────────────────────────┐
    │ INDEX       倒排索引，启动建一次，之后 0-1ms      │
    │ lookup_*()  纯查询                                │
    │ linkify()   补链接、拦假 URL、去重复              │
    └──────────────────────────────────────────────────┘

## 三条铁律

1. **模型判断，代码执行** —— 不写正则去猜用户想干什么
2. **代码只做两件事** —— 查数据、把模型挑的内容格式化成表格
3. **一处实现** —— 名字匹配/预算/品牌只有一份

## 历史教训（写在代码里防复发）

· 词表永远补不完：「前五台」「这几台」「头三个」… 漏一个就整条逻辑失效
  → 所以不猜了，把对话历史交给模型（2026-12-01 架构回调）
· f46a643 那次"提速 4.7 倍"把工具调用换成正则预查，
  从此开始堆词表，堆到 1397 行。现在回到工具调用，775 行。
· 「RTX5060」的 5060 不是预算 —— 数字前面是字母就跳过
· 正则不要嵌套两层 re.sub，容易双重转义（`\\s` → 字面反斜杠+s）
· 模型会照抄带 URL 的长文本行（20 秒）→ 工具返回紧凑 JSON，别返回长 URL
· 模型会自己手写表格且把 A 的链接配给 B → 用 show_table 让代码渲染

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

SYS = """你是电脑选机助手。数据要用工具查，不要凭印象编。

## 怎么拿数据

你有这些工具，需要数据就调，**不要猜**：
- `search_models(keyword, budget, cat, limit, with_review)`
  搜机型。keyword 可以填品牌（联想/华硕）或型号片段（拯救者/RTX5060）；
  budget 是预算上限；用户问优缺点就传 with_review=true
- `get_model(name)`  取某台的完整参数（配置/屏幕/重量/接口/优缺点/质保）
- `show_table(ids, with_review)`  **要列几台给用户看时用它**：
  你只挑出 ids，表格由程序生成（价格和链接程序会填，你不用写）
- `stats(field)`     统计全库（显卡分布/品牌数量/平均价格）
- `list_parts(kind)` 列台式机配件（显卡/CPU/内存/固态…）

**用户要用「前五台」「这几台」「第二台」「上面那个」指代对话上文。
根据对话历史判断他在说哪些机器，然后用当时的条件（品牌、预算）去查，
不要凭空猜型号。拿不准就按上一轮的条件再搜一次。**

**要列清单/对比多台 → 必须调 `show_table`，不要自己在正文里写表格。**
表格程序会生成（价格、链接、配置都由程序填），你只负责挑哪几台，
然后在表格后面补一两句说明。

⚠️ **绝对不要自己手写 markdown 表格**，也不要在正文里重复列价格和链接。
你手写的表格没有链接，用户点不了，而且你抄 URL 容易串行（把 A 的链接配给 B）。

## 数据边界

- 机型库全是笔记本（轻薄本 + 游戏本）
- 台式机是拼装的，工具给的是配件清单（显卡/CPU/内存/固态…）

## 怎么回答

**列多台给用户看**（"列出来""列几台""前五台""这几台""对比一下"）：
先 `search_models` 拿候选，再用 `show_table(n=[1,3,5])` 让程序生成表格。
价格、链接、配置程序自动填，你只要说清挑哪几台、为什么这么挑。
表格后面补一两句总结就行 —— 不必再逐台复述价格和链接，那样又慢又容易抄错。

（当然你也可以自己写，但手写表格没有链接点不了，
而且容易把 A 的链接配给 B，用户点开是另一台。）

**推荐多台**（"推荐几台""挑几个""说下优缺点"）：挑 3-4 台，
每台写成 `[机型名](url)` + 一两句好在哪 + 一句短板。一台一段。
**挑完就结束，不要再把同样的机型列一遍清单** —— 那叫重复，很啰嗦。

**推荐一台**（"推荐一台""哪个好"）：挑一台，`[机型名](url)` +
一两句为什么适合 + 一句要注意的，总共 2-3 句。

⚠️ **凡是提到的机型，每一台都要带链接**（包括顺手提的备选）。
只给第一台带链接、后面的不带，用户点不了，等于没说完。

⚠️ 链接只写成 `[名字](url)` 这一种。**不要在后面再贴一次裸地址**，
也不要写成 `[名字](url) ¥价格 [url](url)` —— 那样页面上一行会出现两个重复链接。

**清单**（"都有哪些""全部列出来"）：资料给几条就列几条，
格式 `名字 ¥价格 链接`。

**讲优缺点**：资料里每台后面有「规格上的好处 / 规格上的短板」，
那就是你能用的素材 —— 直接说事实，例如「内存有插槽能自己加」
「核显没有独立显存」。每台一两句，好的坏的都说，别只拣好的讲。

⚠️ 但这些是**按规格推导**的，不是谁写的评测。不要说「评测认为」
「口碑很好」「大家都说」。只说规格本身意味着什么。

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
          # idx["cat"] 里没有这个 key，查询时自然退回全池。
          "laptop": "笔记本"}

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
        # 🔴 2026-12-01：**derivedNotes 才是这批数据里真正的优缺点来源。**
        #
        #    用户实测（今天 16:20 连问两次"说清楚优缺点"/"评价一下优缺点"）：
        #    系统两次都只回了一张参数表格，一个字评价都没有。
        #
        #    根因：227 台里 pros/cons **全是空**（采集层是爬虫，爬不到评价，
        #    这是 core._pool_to_offer 里刻意留白的）。但数据里其实有
        #    `derivedNotes`：4 条左右「根据规格推导出来的客观提示」，
        #    形如 {kind: pro/con, text, basis}，例如
        #      [pro] 内存有插槽，以后能自己加
        #      [con] 核显机型，没有独立显存，跑不了要独显的任务
        #    **素材一直在，只是 fmt_offer 从来没读它** ——
        #    所以用户问"优缺点"时，模型手上一条都没有，只能干巴巴报参数。
        #
        #    ⚠️ 这些是「按规格推导」不是「谁写的评价」，措辞上别把它
        #       包装成评测结论。给模型看的原始材料如实标注即可。
        _dn = o.get("derivedNotes") or []
        if _dn:
            _ps = [str(x.get("text") or "") for x in _dn
                   if (x.get("kind") == "pro") and x.get("text")]
            _cs = [str(x.get("text") or "") for x in _dn
                   if (x.get("kind") == "con") and x.get("text")]
            if _ps:
                ex.append("规格上的好处：" + "；".join(_ps)[:160])
            if _cs:
                ex.append("规格上的短板：" + "；".join(_cs)[:160])
        if o.get("cooling"):
            ex.append("散热：" + str(o["cooling"])[:100])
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
    """取某类配件清单（显卡/CPU/内存…），只返回有 url 的。"""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(here, "..", "..", "data", "parts.json")
        data = json.load(open(p, encoding="utf-8"))
    except Exception:
        return [], ""
    node = data.get(kind) or {}
    items = [x for x in (node.get("items") or []) if x.get("url")]
    return items[:limit] if limit else items, (node.get("label") or kind)


def brand_models(brand):
    """按品牌取全量机型 —— 含子系列（拯救者 / 小新 / ThinkBook / 来酷）。

    🔴 2026-12-01：**为什么不能再用 lookup_by_name(brand, 40)。**
    #
    #    实测（今日 15:52，用户连问三轮「联想 8000」）：
    #      库里 brand=联想 共 101 台，其中 37 台名字里不含「联想」二字。
    #      lookup_by_name 按名字 token 匹配 + **按价格升序截前 N 台**，
    #      再被 budget 过滤 → 只剩最便宜那 20 台。
    #      拯救者大多 ¥8000 以上，在"截前 40"那一步就被丢了 ——
    #      用户问「联想 8000」永远看不到拯救者，问三轮都不动。
    #
    #    品牌是命名空间：拯救者/小新/ThinkBook/来酷 都是联想的子系列。
    #    按 o["brand"] 字段查（数据已经打好这个标签），不靠名字猜。
    #
    #    但**不能无条件按字段查**：
    #      brand 传进来可能本身就是子系列（「拯救者」），那时要按名字过滤，
    #      否则「拯救者」会返回 101 台全部联想。
    """
    idx = build_index()
    pool = idx["pool"]
    b = (brand or "").strip()
    if not b:
        return []

    # ① 用户说的就是一个完整品牌名（联想/华硕/惠普…）→ 按 brand 字段取全量
    if b in idx["brand"]:
        return list(idx["brand"][b])

    # ② 用户说的是子系列（拯救者/小新/ThinkBook…）或品牌+型号后缀
    #    （「联想小新14」）→ 先按品牌归属缩小，再按名字过滤
    out = []
    for o in pool:
        nm = (o.get("name") or "")
        ob = (o.get("brand") or "")
        if b.lower() in nm.lower():
            out.append(o)
        elif ob and ob.lower() in b.lower():
            # 用户说的是「联想拯救者」这种：品牌对上 + 名字里含剩余部分
            _rest = b.lower().replace(ob.lower(), "").strip()
            if not _rest or _rest in nm.lower():
                out.append(o)
    return out
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        p = os.path.join(here, "..", "..", "data", "parts.json")
        data = json.load(open(p, encoding="utf-8"))
    except Exception:
        return [], ""
    node = data.get(kind) or {}
    items = [x for x in (node.get("items") or []) if x.get("url")]
    return items[:limit] if limit else items, (node.get("label") or kind)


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
    #
    #    ⚠️ 2026-12-01 修一个误伤：原来第二条规则 `\[https?://[^\]\s]*$`
    #       会把**闭合的** `[https://x](https://x)` 也从 `[` 处整段删掉，
    #       留下一个孤零零的 `[`。判据要加"后面确实没有 `](`"这一条。
    text = re.sub(r"\[[^\]\n]*\]\(https?://[^)\s]*$", "", text)
    # 只有「[https://… 到行尾」且**不是** [url](url) 这种闭合形态，才是残链。
    # 用负向断言排除 "](" 紧跟其后的情况。
    text = re.sub(r"\[https?://(?!.*\]\()\S*$", "", text)
    text = re.sub(r"(?<!\()https?://(?!.*\]\()\S*$", "", text)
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



# ══════════════════════════════════════════════════════════════════
# 机型名 → markdown 链接（2026-12-01 从 agent.py 移植）
#
# 🔴 为什么移植：纯模型版此前唯一的耦合点是
#      linkify() → import agent → agent._linkify_models()
#    也就是跑 pure 模式也要把 6641 行的规则版加载进来。
#    用户要求「该把规则去掉就去掉」，这是最后一根线。
#
#    移植的东西本身是**纯格式化**（机型名换成可点链接），
#    不含任何意图判断，本来就该归 pure 版自己。
#    ⚠️ 以后改这里，agent.py 里那份不会跟着变 —— 但那是规则版的事，
#       pure 版以这里为准。
# ═════════════════════════════════════════════════════════════════=

def _linkify_names(text, models=None):
    """把回答里的机型名换成 markdown 链接（2026-11-27）。

    用户要求：「笔记本也能像台式机一样点链接跳转」。
    笔记本推荐的回答是模型自由生成的，模板里插不进链接，
    所以在他输出之后做一次「机型名 → [名称](京东链接)」的替换。

    models 为 None 时自动从**全池**取 —— 不依赖调用方的局部变量
    （踩过坑：eval("m") 在某些分支拿不到，候选数一直是 0）。

    ⚠️ 按名字长度降序替换：「暗影精灵11 锐龙版」要先于「暗影精灵11」，
       否则短名先匹配，长名就接不上了。
    ⚠️ 机型名后面紧跟数字/字母时不替换（防「幻16」吃掉「幻165」）。
    """
    if not text:
        return text

    src = models
    if not src:
        try:
            import core as _core
            src = _core.pool_offers()
        except Exception:
            return text
    if not src:
        return text

    pairs = []
    for m_ in src:
        if not isinstance(m_, dict):
            continue
        n_ = (m_.get("name") or "").strip()
        u_ = (m_.get("url") or "").strip()
        if not (n_ and u_ and len(n_) >= 4):
            continue
        # 🔴 2026-11-27：池子里名字常带括号规格后缀，回答里用短名：
        #    池子「暗影精灵11 锐龙版（R9-8945HX/16G/1T/RTX5060/2.5K 240Hz）」
        #    回答「暗影精灵11 锐龙版」
        #    精确匹配失败 → 同时登记「去掉括号后的短名」作为别名。
        pairs.append((n_, u_))
        _short = re.sub(r"[（(][^）)]*[）)]", "", n_).strip()
        if _short and len(_short) >= 4 and _short != n_:
            pairs.append((_short, u_))
    if not pairs:
        return text
    # 去重（同一机型可能出现多次）
    _seen = set()
    uniq = []
    for n_, u_ in pairs:
        if n_ in _seen:
            continue
        _seen.add(n_)
        uniq.append((n_, u_))
    uniq.sort(key=lambda x: -len(x[0]))

    # 🔴 2026-11-27 修嵌套：按 url 分组，**每个 url 只替换一次**。
    #
    #    踩坑：全名和短名都登记了，短名替换后回答里出现
    #    「[暗影精灵11 锐龙版](url)（R9-8945HX...）」，
    #    全名的正则又把整段（含已替换的链接）当全名匹配，
    #    结果变成 [[短名](url)（规格）](url) 嵌套。
    #
    #    修法：替换过的 url 记下来，同一台机器不再替换第二次。
    # 🔴 2026-11-29 重写：**区间互斥替换**，从根本上杜绝嵌套。
    #
    #    之前用「按长度降序逐个 re.sub」+ 两个守卫，但守卫互相打架：
    #      · 守卫太严 → 长名匹配不上 → 退了更短的 → 串机器
    #      · 守卫放宽 → 长名能匹配 → 但区间跨过已链的短名 → 嵌套
    #
    #    新做法：
    #      ① 扫出**所有**机器名在原文中的所有出现位置（不替换，只记录）
    #      ② 按「区间长度降序」保留，被更长区间覆盖的丢掉
    #      ③ 从后往前替换（倒序插入不影响前面下标）
    #
    #    结果：每段文字最多被包一次，物理上不可能嵌套。
    _spans = []          # (start, end, name, url)
    for _name, _url in uniq:
        _pat = (r"(?<![\]\[()])" + re.escape(_name)
                + r"(?![0-9A-Za-z\u4e00-\u9fff\]\[()])")
        for _mo in re.finditer(_pat, text):
            _spans.append((_mo.start(), _mo.end(), _name, _url))

    # 长区间优先；被已选区间覆盖或交叉的丢弃
    _spans.sort(key=lambda x: (-(x[1] - x[0]), x[0]))
    _picked = []
    for _sp in _spans:
        _s0, _e0 = _sp[0], _sp[1]
        _clash = False
        for _p in _picked:
            if not (_e0 <= _p[0] or _s0 >= _p[1]):     # 有交集
                _clash = True
                break
        if not _clash:
            _picked.append(_sp)

    # 从后往前替换
    _picked.sort(key=lambda x: -x[0])
    out = text
    for _s0, _e0, _name, _url in _picked:
        out = out[:_s0] + "[%s](%s)" % (_name, _url) + out[_e0:]

    return out


def linkify(text):
    """校验 URL + 拦手机型号 + 包 markdown 链接。

    这就是"代码只做格式化"的那一环：
      模型挑机型、说理由 → 这里负责把机型名补成可点的链接、
      把编造的链接降级、把重复的裸地址去掉。
    **不改模型说的话，只修链接形态。**
    """
    text = _strip_phone_models(text)
    text = _clean_urls(text)
    # 🔴 2026-12-01：**不再 import agent（规则版）**。
    #    这里用的是本文件自己的 _linkify_names，纯格式化，零外部依赖。
    text = _linkify_names(text)
    # 补完链接再过一遍校验（防编造 URL / 去重复）
    text = _clean_urls(text)
    # 🔴 2026-12-01：**去掉"链接后面又贴一遍裸地址"的重复。**
    #
    #    实测模型输出：
    #      1. [联想小新Pro14](https://detail.zol.com.cn/2175/...) ¥7999
    #         [https://detail.zol.com.cn/2175/...](https://detail.zol.com.cn/2175/...)
    #    同一行两个一样的链接，页面上很脏。
    #    只删「紧跟在同名链接后面、URL 相同」的那一段，别的一概不动。
    # ① 先处理「[label](url) ¥价 [同一个url](同一个url)」——
    #    整段重复的链接文本，直接删掉第二段（含它的方括号）。
    #    ⚠️ 中间可能夹着价格（`¥7999`），所以 gap 用 [^\n]*? 而不是 \s*。
    def _dedup(m):
        label, url = m.group(1), m.group(2)
        url2 = m.group(4)
        if url.rstrip("/") == url2.rstrip("/"):
            return "[%s](%s)%s" % (label, url, m.group(3))
        return m.group(0)

    text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)([^\n]*?)"
                  r"\[(https?://[^)\]]+)\]\((https?://[^)]+)\)",
                  _dedup, text)
    # ② 再处理「[label](url) 裸url」——把紧跟的裸地址去掉
    #    ⚠️ 必须在 ① 之后，否则 ① 里那段 `[url](url)` 的方括号部分
    #       会先被当成"裸地址"删一半，剩下半个 `[`。
    text = re.sub(r"(\[[^\]]+\]\(https?://[^)]+\))[^\S\n]*(https?://[^\s)\]]+)",
                  lambda m: (m.group(1)
                             if m.group(2).rstrip("/") in m.group(1)
                             else m.group(0)),
                  text)
    return text


def warmup():
    """预热：跑一次最短的模型调用，把模型加载进内存（省首次 7 秒）。

    ⚠️ 这里不能调 call_model —— 那个函数已经并入 _chat_tools
       （工具调用架构统一走一个入口，避免两处各写一份 payload）。
    """
    try:
        _chat_tools([{"role": "user", "content": "hi"}], tools=None, npred=5)
        return True
    except Exception:
        return False


# ══════════════════════════════════════════════════════════════════
# 入口
# ══════════════════════════════════════════════════════════════════

MAX_TOOL_ROUNDS = 4


def _chat_tools(msgs, tools=None, npred=None):
    """带 tools 的一次模型调用，返回整个 message（可能是 tool_calls）。"""
    body = {"model": MODEL, "messages": msgs, "stream": False, "think": False,
            "options": {"num_predict": npred or NUM_PREDICT_LIST,
                        "temperature": 0, "num_ctx": NUM_CTX}}
    if tools:
        body["tools"] = tools
    d = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        OLLAMA + "/api/chat", data=d,
        headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=200) as r:
        o = json.loads(r.read().decode("utf-8"))
    return o.get("message") or {}


def answer(user_text, known=None, asked=None, last_stage=None,
           seen=None, focus=None, verbose=False, history=None,
           session_id=None):
    """纯模型入口 —— 模型自己调工具查数据。

    🔴🔴 2026-12-01 架构回调（用户纠正）：

      用户原话：「为什么还是看词表？模型不能去理解吗」

      查证：
        · route-v10-q8 的 capabilities 里就有 'tools'
        · 给它对话历史后，实测它能正确理解
            「告诉我前五台」→ search_models(keyword=联想, budget=8000, limit=5)
            「这几台有什么短板」→ search_models(keyword=联想, budget=8000)
            「第二台和第三台比一下」→ 直接说出第二台是拯救者R9000P
        · 而正则词表永远补不完（前五台/这几台/头三个/其中的…）

      所以改回 63f2dc9 的设计（那次 f46a643「提速 4.7 倍」把工具调用
      换成了正则预查，从那之后就开始堆词表，堆到今天）。

      **代码只做两件事：执行查询、格式化结果。**
      判断用户要什么、该查什么、该怎么说 —— 全部交给模型。
    """
    t0 = time.time()
    build_index()

    kn = dict(known or {})

    # ── 组装消息：系统提示 + 历史 + 这一句 ──
    msgs = [{"role": "system", "content": SYS}]

    # 🔴 关键：**把对话历史给模型**。它靠这个理解"前五台""这几台""第二台"。
    #    以前 history 参数一直存在但从未使用，模型每轮都是失忆的。
    _hist = [h for h in (history or [])
             if h.get("role") in ("user", "assistant") and h.get("content")]
    for h in _hist[-8:]:
        msgs.append({"role": h["role"], "content": str(h["content"])[:1500]})

    # 上一轮定下的条件（模型也需要知道，避免重复问）
    _ctx = []
    if kn.get("budget"):
        _ctx.append("预算 %s 元" % kn["budget"])
    if kn.get("brand"):
        _ctx.append("品牌 %s" % kn["brand"])
    if kn.get("cat"):
        _ctx.append("品类 %s" % CAT_CN.get(kn["cat"], kn["cat"]))
    if kn.get("_lastFocus"):
        try:
            _o = core.get_offer(kn["_lastFocus"])
            if _o:
                _ctx.append("刚才在说「%s」" % _o.get("name"))
        except Exception:
            pass

    msgs.append({"role": "user", "content": user_text or ""})

    # ── 工具调用循环 ──
    try:
        from pure_tools import TOOLS, TOOL_IMPL
        # 🔴 把"这一轮属于哪个用户"告诉工具层。
        #    「前五台」是下一轮才问的，那时已经是新线程/新请求了，
        #    工具层要靠 uid 找回上一轮搜出来的那批机型。
        import pure_tools as _pt
        _pt.set_session(session_id or "anon")
    except Exception:
        TOOLS, TOOL_IMPL = [], {}

    reply = ""
    used = []
    tables = []          # 模型调 show_table 时，代码渲染好的表格
    npred = NUM_PREDICT_LIST

    for _round in range(MAX_TOOL_ROUNDS):
        try:
            m = _chat_tools(msgs, tools=TOOLS, npred=npred)
        except Exception as e:
            reply = "（模型调用失败：%s）" % str(e)[:80]
            break

        calls = m.get("tool_calls") or []
        if not calls:
            reply = (m.get("content") or "").strip()
            break

        # 模型要查数据 → 执行，把结果喂回去
        msgs.append({"role": "assistant",
                     "content": m.get("content") or "",
                     "tool_calls": calls})
        for c in calls:
            fn = (c.get("function") or {})
            name = fn.get("name")
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            args = args or {}
            impl = TOOL_IMPL.get(name)
            if impl:
                try:
                    result = impl(**args)
                except Exception as e:
                    result = "工具出错：%s" % str(e)[:100]
            else:
                result = "没有这个工具：%s" % name
            used.append({"tool": name, "args": args})

            # 🔴 show_table：表格由代码渲染，**直接给用户看**，不喂回模型。
            #    这样模型不用背 url、不用抄价格，也就不会抄错 ——
            #    用户要的正是「模型挑、代码排版」。
            if isinstance(result, str) and result.startswith("$$TABLE$$"):
                tables.append(result[len("$$TABLE$$"):])
                msgs.append({"role": "tool",
                             "content": "表格已生成，用户已看到。"
                                        "你在正文里不要再重复列这几台的价格和链接。",
                             "tool_name": name})
            else:
                msgs.append({"role": "tool", "content": str(result)[:8000],
                             "tool_name": name})
        npred = NUM_PREDICT_LIST
    else:
        # 轮数用完还没收敛 → 再要一次纯文本
        try:
            m = _chat_tools(msgs, tools=None, npred=NUM_PREDICT_LIST)
            reply = (m.get("content") or "").strip()
        except Exception as e:
            reply = "（模型调用失败：%s）" % str(e)[:80]

    # 表格在前，模型的说明在后（用户先看到货，再看话）
    if tables:
        reply = ("\n\n".join(tables) +
                 (("\n\n" + reply) if reply.strip() else ""))
    if not reply:
        reply = "这个我没查到，换个说法或者告诉我更多条件？"

    # ── 槽位：从**模型实际传的工具参数**回写（比正则猜准得多）──
    nk = dict(kn)
    for u in used:
        a = u.get("args") or {}
        if a.get("budget"):
            try:
                nk["budget"] = int(a["budget"])
            except (TypeError, ValueError):
                pass
        if a.get("cat") in ("thin", "gaming"):
            nk["cat"] = a["cat"]
        if a.get("keyword"):
            kw = str(a["keyword"]).strip()
            # 只有确实是库里品牌时才记 brand（keyword 也可能是型号/显卡）
            try:
                if kw in build_index()["brand"]:
                    nk["brand"] = kw
            except Exception:
                pass
        if u.get("tool") == "list_parts" and a.get("kind"):
            nk["part"] = a["kind"]

    # 🔴 2026-12-01：**槽位只认模型传的工具参数**，不再用正则兜底。
    #    原来这里会调 extract() 再猜一遍用户说了什么。
    #    那是词表架构的残留：模型自己知道它查了什么，
    #    正则再猜一遍只会跟模型打架（比如模型传 keyword=None 表示"不限"，
    #    正则硬塞一个 brand 进去，下一轮就串了）。
    #    用户要的是「模型理解、代码照办」，这里就不该有第二个大脑。

    # ── 记 focus：回答里最靠前的机型 ──
    try:
        _best = None
        for o in build_index()["pool"]:
            nm = o.get("name") or ""
            if len(nm) < 6:
                continue
            _pos = (reply or "").find(nm)
            if _pos < 0:
                _short = re.sub(r"[（(][^)）]*[)）]", "", nm).strip()
                if len(_short) >= 6:
                    _pos = (reply or "").find(_short)
            if _pos >= 0 and (_best is None or _pos < _best[0]):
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
        "fabricated_words": [], "direct": False,
        "tools_used": used,
        "ms": int((time.time() - t0) * 1000),
    }
