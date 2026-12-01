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


def _introduces_new_scope(t):
    """这一轮有没有**引入新的筛选范围**（新品牌/新品类/新预算/新用途）。

    🔴 2026-12-01：给"继承上一轮条件"做兜底判据。

    为什么不用指代词词表：
      口语里指代上一批的说法补不完 —— 「前五台」「这几台」「其中的」
      「头三个」「刚才那些」「上面那几个」… 实测「告诉我前五台的优缺点」
      就因为词表没收录"前五台"，品牌整个丢了，回了惠普/东芝/华硕。

    换判据：**没有新条件 = 他还在说上一轮那批**。
      有 → 按新的来（不能把上一轮品牌硬塞给新需求）
      无 → 继承（这才是"上下文接得上"）

    ⚠️ 只在"这一轮没解析出 brand"时才用，不影响用户明说了品牌的情况。
    """
    t = (t or "")
    tl = t.lower()
    # 新品牌
    for b in BRANDS:
        if b.lower() in tl:
            return True
    # 新品类
    if re.search(r"游戏本|轻薄本|台式|装机|主机|配件|显卡|cpu|处理器|内存|固态|"
                 r"硬盘|主板|电源|机箱|散热", tl):
        return True
    # 新预算（出现金额）
    if re.search(r"\d+\s*[w万]|\d{3,6}\s*元|预算|价位|以内的|不超过", t):
        return True
    # 新用途
    if re.search(r"打游戏|办公|上课|写代码|编程|剪视频|渲染|建模|设计|"
                 r"带着走|便携|出差", t):
        return True
    # 排除条件
    if re.search(r"不要|排除|不含", t):
        return True
    return False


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
                          r"详细|具体|全部|所有|"
                          # 🔴 2026-12-01 补：口语里指代上一批的说法
                          #    实测 16:47「告诉我**前五台**的优缺点」
                          #    → 词表没有"前五台" → brand 丢了 →
                          #    回了惠普/东芝/华硕（用户明说要联想）
                          r"前\s*[一二三四五六七八九十\d]+\s*[台个款]|"
                          r"这几台|那几台|上面(的|那)|刚才(的|那)|"
                          r"这\s*[几\d]+\s*台|这\s*[三五七九十]+台|"
                          r"第\s*[一二三四五六七八九十\d]+\s*[台个]|"
                          r"它们|其[中他]", t))
    # 🔴 2026-12-01：**"纠正上一轮条件"也是接着说，要继承上下文。**
    #
    #    实测（今日 15:52 第三轮）：
    #      轮1「预算8000 联想」→ 推了小新Pro14
    #      轮3「我的预算是8000啊」→ brand=None → 掉进品类分支
    #        → 回了「华硕F454LJ5200」（用户明说要联想，来了一台华硕）
    #
    #    这句话没有"他们/这台"这类指代词，但「我的预算是…啊」是在
    #    **纠正**上一轮的条件，语境必须留着。同理还有「太便宜了」
    #    「能不能贵点」「换个价位」「不看这个」——都是在原有条件上改一项。
    if not _ref:
        # 「调几台」「挑几台」「来几台」= 让系统从库里挑，是在上一轮条件上继续
        _ref = bool(re.search(
            r"我的?预算|预算是|预算.*?[啊呀吧]|太(便宜|贵)|便宜了|贵了|"
            r"能不能(贵|便宜)|换个价|不那么便宜|要.*?左右|再(贵|便宜)|"
            r"^(调|挑|来|选|找)几?台", t))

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
    #
    #    🔴 2026-12-01 二次修：**词表猜不全，要加"没引入新范围就继承"这条兜底。**
    #       实测 16:47「告诉我**前五台**的优缺点」→ 词表没有"前五台"
    #       → brand 丢了 → 回惠普/东芝/华硕（用户明说要联想）。
    #       口语里指代上一批的说法无穷无尽（前五台 / 这几台 / 其中的 /
    #       头三个 / 刚才那些…），靠枚举永远补不完。
    #
    #       换判据：**这一轮有没有引入新的筛选范围？**
    #         有（说了新品牌/新品类/新预算/新用途）→ 按新的来
    #         没有                                  → 他还在说上一轮那批 → 继承
    #       这条比词表稳，因为它不依赖"猜用户用了哪个指代词"。
    if not cl["brand"]:
        if _ref:
            cl["brand"] = kn.get("brand")
        elif kn.get("brand") and not _introduces_new_scope(t):
            cl["brand"] = kn["brand"]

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
    #
    # 🔴🔴 2026-12-01 用户纠正，这是本次最重要的一条：
    #
    #   用户原话：「代码直出，又会把意图路由到已知代码上，问题很大。
    #              我想要的是，代码能够快速把**模型挑选的内容**给格式化，
    #              而不是准备好一个死的表格给列出来，而且动不动就路由到这里」
    #
    #   我之前的实现做反了：
    #     extract() 用正则猜"他要清单" → gather() 拼好死表格
    #     → answer() 直接 return，**模型一次都没被调用**
    #   于是「给我推荐几台，还要说清楚优缺点」必然失败 ——
    #   表格里根本没有评价的位置，模型也没有机会说。
    #
    #   现在按用户的架构意图改：
    #     · `want_list` 只表示**真·全量罗列**（"所有""全部""列出全部"
    #       "详细数据""分布"）—— 这类是纯数据，脚本直出确实合理
    #     · 「推荐几台」「挑几个」「说下优缺点」= **要模型挑**，
    #       不走脚本直出；代码只负责把模型选中的机型格式化成链接/行
    #
    #   ⚠️ 特别注意：`几台` 是**量词**不是计数。
    #       「推荐几台」= 挑几个给我 ≠ 「库里几台」= 统计。
    #       这个坑 agent.py 里记过（2026-11-23「放宽预算推荐几台」误走 analyze），
    #       我在 pure 版又踩了一次。
    cl["want_list"] = bool(re.search(
        r"所有|全部(?!部)|列出|列举|都有什么|都有哪些|有哪些|清单|多少台|分布|统计|"
        r"详细数据|详细参数|具体参数|配置单|"
        r"(机型|型号|机器|产品)\s*$",
        t))
    # 「几台」单独判：只有明确在问数量（库里/一共/有多少）才算统计
    if re.search(r"(库里|一共|总共|总共|有多少|有多少台)\s*[^，。]{0,4}几台|几台(机器|机型)", t):
        cl["want_list"] = True
    # 推荐/挑选语气 → 要模型挑，不是全量罗列
    if re.search(r"推荐|帮我(选|挑|找)|挑几个|挑几台|选几个|来几台|"
                 r"哪个好|怎么选|买什么", t):
        cl["want_list"] = False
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
        # 🔴 2026-12-01：**品牌要按 brand 字段查全，不能只取前 40 台。**
        #
        #    实测（今天 15:52 用户连问三轮「联想 8000」）：
        #      库里有 101 台品牌=联想，其中 37 台名字里不含「联想」二字
        #      （拯救者 / 小新 / ThinkBook —— 全是联想的子系列）。
        #      原来 `lookup_by_name(brand, 40)` 先按价格升序截前 40 台，
        #      再被 budget<=8000 过滤 → 只剩 20 台便宜的。
        #      **拯救者大多在 8000 以上，在"截前 40"那一步就被丢了**，
        #      用户问"联想 8000"永远看不到拯救者。
        #
        #    这和「联想 == 联想小新14」是两回事：品牌是命名空间，
        #    子系列（拯救者/小新/ThinkBook/来酷）都归它。按字段查才对。
        hit = brand_models(cl["brand"])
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
            # 🔴 2026-12-01：**有预算时要按"接近预算"取，不能给最便宜的。**
            #
            #    用户实测（今天 15:52 那四轮）：
            #      「预算8000想要一台联想，推荐一下」→ 推 小新14 ¥3699
            #      「我的预算是8000啊」              → 还是 ¥3699
            #      「太便宜了，要8000左右的」         → 还是 ¥3699
            #    连问三轮都不动，因为 lookup_by_name 按价格**升序**返回，
            #    下面 hit[:max_rows] 截前几行 → 永远是库里最便宜那批。
            #    预算在这条路上只当了"上限"，等于告诉用户"8000 能买的都在这，
            #    最便宜的先看" —— 完全不是他说的话。
            #
            #    预算的语义是"我想花这么多"，所以按 |price - budget| 升序，
            #    让贴近预算的先出来。这是数据层排序，不改模型措辞。
            hit.sort(key=lambda o: abs((o.get("price") or 0) - cl["budget"]))
        hit = [o for o in hit if not banned(o, cl["exclude"])]
        if hit:
            blocks.append("## 「%s」相关机型（%d 台%s）"
                          % (cl["brand"], len(hit),
                             ("，¥%g 以内" % cl["budget"]) if cl["budget"] else ""))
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
                    # 🔴 2026-12-01：**推荐类也要带优缺点素材。**
                    #    用户说「推荐几台，说清楚优缺点」→ want_list=False
                    #    → 走这里 → 原来 full=False → 数据里连带
                    #    「规格上的好处/短板」都没有，模型想讲也没素材。
                    #    判定：这轮如果问了评价（优缺点/怎么样/值不值/
                    #    好不好），就给 full。只加素材，不限制模型怎么说。
                    _ask_eval = bool(re.search(
                        r"优缺点|优点|缺点|评价|点评|好评|差评|值得|值不值|"
                        r"怎么样|好不好|坑|短板|不足|对比|区别|差异",
                        cl.get("_text") or ""))
                    ln = fmt_offer(o, full=(cl["is_detail"] and len(hit) <= 3)
                                   or _ask_eval)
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

    # ── 是否脚本直出 ──
    #
    # 🔴🔴 2026-12-01 用户纠正：**直出要窄，不能动不动就走上这条路。**
    #
    #   用户原话：「代码直出，又会把意图路由到已知代码上，问题很大。
    #              我想要的是，代码能够快速把**模型挑选的内容**给格式化，
    #              而不是准备好一个死的表格给列出来，而且动不动就路由到这里」
    #
    #   直出快的意义是"省掉模型吐几千字"，不是"省掉模型思考"。
    #   所以只在**用户真的要全量、且内容是纯数据**时才直出：
    #     「库里所有显卡」「列出全部联想机型」「库里有哪些品牌」
    #   而下面这些**必须让模型挑**：
    #     「推荐几台8000的」「挑几个说下优缺点」「帮我选一台」
    #     「太便宜了」「哪个好」—— 这些都要判断，不是罗列。
    #
    #   判据（四条都满足才直出）：
    #     ① 用户明确要全量（want_list）
    #     ② 没有推荐/挑选/评价语气
    #     ③ 行数是纯数据（表格/链接行）
    #     ④ 用户没在问评价（优缺点/怎么样/值不值）
    _ask_eval = bool(re.search(
        r"优缺点|优点|缺点|评价|点评|好评|差评|值得|值不值|怎么样|"
        r"好不好|坑|短板|不足|对比|区别|差异|哪个好", cl.get("_text") or ""))
    _ask_pick = bool(re.search(
        r"推荐|帮我(选|挑|找)|挑几个|挑几台|选几个|来几台|买什么|怎么选",
        cl.get("_text") or ""))
    pure_list = bool(cl["want_list"] and rows and len(rows) >= 3
                     and not _ask_eval and not _ask_pick)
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


def linkify(text):
    """校验 URL + 拦手机型号 + 包 markdown 链接。

    这就是"代码只做格式化"的那一环：
      模型挑机型、说理由 → 这里负责把机型名补成可点的链接、
      把编造的链接降级、把重复的裸地址去掉。
    **不改模型说的话，只修链接形态。**
    """
    text = _strip_phone_models(text)
    text = _clean_urls(text)
    try:
        import agent as _b
        text = _b._linkify_models(text)
    except Exception:
        pass
    # linkify_models 也会自己加链接，再过一遍校验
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
    try:
        call_model([{"role": "user", "content": "hi"}], npred=5)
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
           seen=None, focus=None, verbose=False, history=None):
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

    # 上一句用户明说的品牌也要记（模型可能没传 keyword，但用户说了）
    try:
        _cl = extract(user_text, {})
        for k in ("budget", "brand", "cat"):
            if _cl.get(k) and k not in nk:
                nk[k] = _cl[k]
        if _cl.get("exclude"):
            nk["_exclude"] = _cl["exclude"]
    except Exception:
        pass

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
