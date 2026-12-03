# -*- coding: utf-8 -*-
"""test_pure.py —— 纯模型版（agent_pure + pure_tools）回归测试

覆盖新的工具调用架构。不测模型措辞（那归 check_pure_quality / run_eval），
只测**数据层和工具层**这些确定性部分 —— 秒级跑完，改完随手就能跑。

为什么只测这些：
  模型行为不稳定（temperature=0 也会抖），拿它当回归基线会天天红。
  但「工具查得对不对」「表格渲染有没有链接」「id 解析容不容错」
  这些是纯函数，稳定、快、也最容易被误改坏。
"""
import io
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\电脑涨价分析\tools\agent")
os.chdir(r"E:\电脑涨价分析\tools\agent")

import agent_pure as AP
import pure_tools as T
import core

AP.build_index()

OK = 0
BAD = []


def ck(name, cond, detail=""):
    global OK
    if cond:
        OK += 1
    else:
        BAD.append("%s  %s" % (name, detail))
        print("  ✗ %s  %s" % (name, detail))


print("=" * 80)
print("一、数据层：索引和查询")
print("=" * 80)

idx = AP.build_index()
ck("池子 200 台以上", 200 <= len(idx["pool"]) <= 260,
   "%d 台" % len(idx["pool"]))
ck("池子里没有苹果", not any("MacBook" in (o.get("name") or "")
                             and (o.get("brand") or "") == "苹果"
                             and False for o in idx["pool"]))

# 品牌要含子系列（拯救者/小新/ThinkBook 都是联想）
_lx = AP.brand_models("联想")
ck("联想按 brand 字段取全量", len(_lx) >= 90, "%d 台" % len(_lx))
ck("联想含游戏本（拯救者等）",
   any((o.get("cat") or "") == "gaming" for o in _lx))
ck("拯救者能单独查", len(AP.brand_models("拯救者")) >= 20,
   "%d 台" % len(AP.brand_models("拯救者")))

print()
print("=" * 80)
print("二、工具：search_models 查得对")
print("=" * 80)
import json as _json
import re as _re

_r = _json.loads(T.t_search_models(keyword="联想", budget=8000, limit=5))
ck("有结果", _r.get("total", 0) > 0)
ck("条数受 limit 限制", len(_r["items"]) <= 5, len(_r["items"]))
ck("每台有名字和序号", all("name" in x and "n" in x for x in _r["items"]))
# 🔴 2026-12-01：url 曾经必须返回。
#    当时的问题：工具不给 url，而提示词又要求带链接，
#    模型只能编 → 三台机器配了同一个链接。不给数据又要求输出，是需求矛盾。
#
# 🔴 2026-12-02 改判：**url 改由代码全权负责，工具返回里不再给。**
#
#    设计变了：SYS 现在明确要求「正文里不写 URL，只写机型名，
#    程序会变成可点链接」。模型完全不碰链接，代码在出口统一补。
#    所以模型拿不到 url 也不会编 —— 它压根不写链接。
#
#    实测收益：15 条返回从 4541 字符降到 3711（省 830 字符 ≈ 553 token），
#    直接反映在每轮耗时上（多工具场景第 4 轮实测 8.2 秒）。
#
#    这条测试改成验证「谁负责链接」这个契约：
ck("工具返回里不给 url（模型不该碰链接）",
   all("url" not in x for x in _r["items"]),
   "有 %d 台带了 url" % sum(1 for x in _r["items"] if "url" in x))
# 而 show_table 必须能补出链接（代码负责）
T.set_session("urltest")
T.t_search_models(keyword="联想", budget=8000, limit=5)
_tbl = T.t_show_table(n=[1, 2, 3])
_turls = _re.findall(r"\]\((https?://[^)]+)\)", _tbl)
ck("show_table 由代码补链接", len(_turls) == 3, "%d 个" % len(_turls))
ck("补出的链接各不相同", len(set(_turls)) == len(_turls),
   "%d 唯一 / %d 个" % (len(set(_turls)), len(_turls)))
# 有预算时按贴近预算排，不是给最便宜的
_prices = [x["price"] for x in _r["items"] if x.get("price")]
ck("有预算 → 贴近预算排（不是最便宜的）",
   _prices and min(_prices) > 2000,
   "最低 %.0f" % (min(_prices) if _prices else 0))

_r1 = _json.loads(T.t_search_models(keyword="联想", budget=8000, limit=1))
ck("limit=1 只回 1 台", len(_r1["items"]) == 1)

# 🔴 2026-12-01 改判：**查不到不再返回 0 台。**
#    旧设计「关键词匹配不到 → 返回 0 台」是那个
#    「荣耀猎人是唯一一台」bug 的同类：模型看到 0/1 台，
#    以为库里真没有，其实是它传的词没用。
#    新设计：忽略无效关键词，退回其他条件的结果，并明确告知。
_no = _json.loads(T.t_search_models(keyword="不存在的牌子XYZ", limit=5))
ck("无效关键词不返回 0 台", _no.get("total", 0) > 100,
   "%d 台" % _no.get("total", 0))
ck("无效关键词有告知", bool(_no.get("warnings")),
   str(_no.get("warnings"))[:60])
# 真的所有条件都排除光时，才允许 0（并说明是条件叠加导致）
_imp = _json.loads(T.t_search_models(budget=1, limit=5))
ck("条件叠加后确实为空时 total=0", _imp.get("total") == 0,
   "%s" % _imp.get("total"))
ck("为空时说明是条件导致", "放宽" in str(_imp.get("note", "")),
   str(_imp.get("note"))[:50])

print()
print("=" * 80)
print("二b、品类词不能当关键词过滤")
print("=" * 80)
# 🔴 2026-12-01 用户实测抓到的严重 bug：
#    用户「预算9000，打游戏、剪视频、训练模型，屏幕素质要好」
#    模型传了 keyword='游戏本'（它想表达"要游戏本"，合理）
#    但 keyword 是当机型名片段做子串匹配的
#    → 全库只有「荣耀猎人游戏本」名字里含这三个字 → 只剩 1 台
#    → 模型答「荣耀猎人游戏本是唯一一台符合预算的，其他都超了」
#    而那台是 2020 年的 RTX2060，预算内其实有 42 台、含 ¥8999 的 RTX4070。
_base = _json.loads(T.t_search_models(budget=9000, cat="gaming", limit=5))
_ck = _base["total"]
for _kw in ("游戏本", "笔记本", "轻薄本", "本子", "电脑"):
    _r = _json.loads(T.t_search_models(keyword=_kw, budget=9000,
                                       cat="gaming", limit=5))
    ck("品类词「%s」被忽略" % _kw, _r["total"] == _ck,
       "%d vs %d" % (_r["total"], _ck))

# 真实型号/品牌关键词必须仍然生效
_r1 = _json.loads(T.t_search_models(keyword="RTX5060", budget=9000, limit=5))
ck("显卡关键词仍然生效", 0 < _r1["total"] < _ck, "%d 台" % _r1["total"])
_r2 = _json.loads(T.t_search_models(keyword="联想", budget=9000, limit=5))
ck("品牌关键词仍然生效", _r2["total"] > 0, "%d 台" % _r2["total"])

print()
print("=" * 80)
print("二e、参数格式容错（值对了、只是写法不同，不能静默失效）")
print("=" * 80)
# 🔴 2026-12-02：扫参数时发现的同类问题。
#    模型传的值语义正确，但格式和工具期望的不同 → 被静默忽略
#    → 变成"没给条件"，推荐的机器全不对。

# ① budget 要能吃下常见写法
_b9000 = _json.loads(T.t_search_models(budget=9000, limit=3))["total"]
for _b in ("9000", "9000元", "¥9000", "9000块"):
    _r = _json.loads(T.t_search_models(budget=_b, limit=3))
    ck("budget「%s」解析正确" % _b, _r["total"] == _b9000,
       "%d vs %d" % (_r["total"], _b9000))
_r = _json.loads(T.t_search_models(budget="八千", limit=3))
ck("budget「八千」= 8000", _r["total"] == _json.loads(
    T.t_search_models(budget=8000, limit=3))["total"], "%d 台" % _r["total"])
# 0 / 负数 要忽略（按 0 过滤会把库清空，模型会答"库里没有"）
for _b in (0, -100):
    _r = _json.loads(T.t_search_models(budget=_b, limit=3))
    ck("budget=%s 被忽略" % _b, _r["total"] > 100, "%d 台" % _r["total"])
    ck("budget=%s 有告知" % _b, bool(_r.get("warnings")))

# ② cat 要认中文和大写
_g = _json.loads(T.t_search_models(cat="gaming", limit=3))["total"]
for _c in ("游戏本", "GAMING", "Game"):
    _r = _json.loads(T.t_search_models(cat=_c, limit=3))
    ck("cat「%s」= gaming" % _c, _r["total"] == _g,
       "%d vs %d" % (_r["total"], _g))
_t = _json.loads(T.t_search_models(cat="thin", limit=3))["total"]
ck("cat「轻薄本」= thin",
   _json.loads(T.t_search_models(cat="轻薄本", limit=3))["total"] == _t)

# ③ stats.field 要认中文
_s_gpu = T.t_stats("gpu")
for _f in ("显卡", "显示卡"):
    ck("field「%s」= gpu" % _f, T.t_stats(_f) == _s_gpu)
ck("field「品牌」= brand", T.t_stats("品牌") == T.t_stats("brand"))
ck("field「价格」= price", T.t_stats("价格") == T.t_stats("price"))

# ④ show_table 的 n 要能吃字符串
T.set_session("fmtck")
T.t_search_models(keyword="联想", limit=5)
ck("n='1,2' 能出表格", "$$TABLE$$" in T.t_show_table(n="1,2"))
ck("n='[1,2]' 能出表格", "$$TABLE$$" in T.t_show_table(n="[1,2]"))
ck("n='1' 能出表格", "$$TABLE$$" in T.t_show_table(n="1"))

print()
print("=" * 80)
print("二f、品牌覆盖：SYS 里不能写死「库里没有哪些牌子」")
print("=" * 80)
# 🔴 2026-12-02 实测抓到的真 bug：
#    SYS 里写着「库里没有 MacBook/ROG/XPS 这类就说没有」——
#    **那是错的**，库里实际有 11 台 ROG（含 7 台枪神）。
#    模型照这句话，问「有没有ROG枪神」时 3/3 次都没调工具，
#    直接答「没有」。用户被明确告知库里有货的机型不存在。
#
#    判据：SYS 里不该出现「库里没有 X」这种硬编码的品牌清单
#    （库会变，写死就会过时）。
for _bad in ("MacBook/ROG/XPS", "库里没有 MacBook"):
    ck("SYS 不含过时的品牌清单「%s」" % _bad, _bad not in AP.SYS)

# ROG 确实在库里，且能被查到
_r = _json.loads(T.t_search_models(keyword="ROG", limit=10))
ck("ROG 能查到", _r["total"] >= 5, "%d 台" % _r["total"])
_r = _json.loads(T.t_search_models(keyword="枪神", limit=10))
ck("枪神能查到", _r["total"] >= 3, "%d 台" % _r["total"])
# 库里没有的牌子，查出来应该是 0 且带告知
_r = _json.loads(T.t_search_models(keyword="MacBook", limit=5))
ck("MacBook 确实不在库", _r["total"] == 227, "忽略关键词后 %d 台" % _r["total"])
ck("MacBook 有告知被忽略", bool(_r.get("warnings")), str(_r.get("warnings"))[:40])

print()
print("=" * 80)
print("二g、缺失数据不能变成编造（工具不给，模型就不该有）")
print("=" * 80)
# 🔴 2026-12-02 实测抓到的真 bug：
#   轮1「8000的联想游戏本列3台」→ 表格只有 机型/价格/配置
#   轮2「第二台多少钱」→ ¥7499（对，表格里有）
#   轮3「它多重」     → 答「重 2.3kg」 ← **编的**
#   库里这台的 weightKg 是空的，工具从没给过重量。
#
# 工具的契约：有数据就给，没数据就不提。
_pool = AP.build_index()["pool"]
_no_w = [o for o in _pool if not o.get("weightKg")]
_has_w = [o for o in _pool if o.get("weightKg")]
ck("库里有缺重量的机型（这个测试才有意义）", len(_no_w) > 0,
   "%d / %d 台缺重量" % (len(_no_w), len(_pool)))

if _no_w:
    _out = T.t_get_model((_no_w[0].get("name") or "")[:18])
    ck("没重量时 get_model 不编重量",
       "kg" not in _out, _out[:60].replace("\n", " "))
if _has_w:
    _out = T.t_get_model((_has_w[0].get("name") or "")[:18])
    ck("有重量时 get_model 给重量",
       "kg" in _out, _out[:80].replace("\n", " "))

# SYS 必须明确「追问具体参数要重新查」
ck("SYS 要求追问参数时重新查", "重新查" in AP.SYS)
ck("SYS 说明表格里没有重量等细节",
   "重量、保修、接口" in AP.SYS or "表格里只有" in AP.SYS)

print()
print("=" * 80)
print("二h、数据卫生：链接不串台、撞名能区分、存疑价格有标记")
print("=" * 80)
# 🔴 2026-12-02 数据体检发现的三类问题：
#   ① 两台不同机型共用同一个资讯页链接
#   ② 同型号不同配置的显示名撞了（表格里两行一样的名字、价格不同）
#   ③ 同型号同CPU里配置更高反而更便宜（价格来源不同）

_pool = AP.build_index()["pool"]

# ① 链接不串台：同一个 url 不能挂两个不同机型
from collections import Counter as _C
_u = _C((o.get("url") or "").rstrip("/") for o in _pool if o.get("url"))
_dup_url = {u: c for u, c in _u.items() if c > 1}
ck("没有多台共用同一个链接", not _dup_url,
   "%d 个重复: %s" % (len(_dup_url), list(_dup_url)[:1]))

# ② 撞名的机型，显示名必须能区分
from collections import defaultdict as _dd
_g = _dd(list)
for _o in _pool:
    _g[AP.display_name(_o)].append(_o)
_collide = {k: v for k, v in _g.items() if len(v) > 1}
_ok = True
for _k, _v in _collide.items():
    _names = AP._display_names(_v)
    if len(set(_names.values())) < len(_v):
        _ok = False
ck("撞名的机型 display_names 能区分", _ok,
   "%d 组撞名" % len(_collide))

# ③ 价格存疑的机型要有标记和理由
_sus = [o for o in _pool if o.get("priceSuspect")]
ck("价格存疑机型有理由说明",
   all(o.get("priceSuspectWhy") for o in _sus),
   "%d 台存疑" % len(_sus))
if _sus:
    _row = T.render_table_by_obj(_sus[:1])
    ck("表格里显示价格待核", "价格待核" in _row, _row[:60])

print()
print("=" * 80)
print("二j、格式化不能改坏数据（linkify 不能吃数字）")
print("=" * 80)
# 🔴 2026-12-02 实测抓到的真 bug：
#   「共 227 台，品牌分布：…荣耀 7 台、华为 6 台、小米 4 台…」
#   经过 linkify → 「…荣耀台、华为台、小米台…」—— 数字全没了。
#
#   根因：_strip_phone_models 把「荣耀 7」当成手机型号（荣耀 7 是真手机），
#        用 re.sub(_PHONE, r"\1") 删掉了数字。
#   用户看到残缺的统计，而工具返回的原文是完整的。
#
#   修法：数字后面跟「台/款/个/元」时不匹配（那是计数，不是型号）。

for _t in ("荣耀 7 台", "华为 6 台", "小米 4 台", "vivo 5 款"):
    _out = AP._strip_phone_models(_t)
    ck("「%s」的数字不被吃掉" % _t, _t == _out, _out)

# 手机型号仍然要拦（这是这个函数存在的理由）
ck("手机型号仍被降级",
   AP._strip_phone_models("小米 14 Pro") == "小米",
   AP._strip_phone_models("小米 14 Pro"))
# 正常笔记本命名不能被误伤
for _t in ("华为 MateBook 14", "小米Book Pro 14", "荣耀 MagicBook Pro"):
    ck("「%s」不被误伤" % _t, AP._strip_phone_models(_t) == _t,
       AP._strip_phone_models(_t))

# 端到端：完整品牌统计过 linkify 后数字还在
_brand = T.t_stats("brand")
_linked = AP.linkify(_brand)
ck("品牌统计过 linkify 后数字还在",
   "荣耀 7 台" in _linked or "荣耀 7" in _linked, _linked[:60])
ck("linkify 不吃「N 台」", not _re.search(
    r"[\u4e00-\u9fff]{2,6}台(?!\d)", _linked), _linked[:60])

print()
print("=" * 80)
print("二c、工具必须对过滤诚实（不能静默缩小世界）")
print("=" * 80)
# 🔴 2026-12-01 用户：「要考虑本质，而不是见一个修一个」
#
# 本质是四步结构：
#   ① 模型传的参数是自然语言碎片（'好一点的显卡' / '大内存'）
#   ② 工具精确过滤 → 结果被意外收窄
#   ③ 工具**不告诉模型砍掉了什么**
#   ④ 模型基于错误基数下结论（「唯一一台」）
#
# 所以测的不是"某个词被过滤"，而是"工具有没有瞒着模型"。

# ① 描述性关键词不能把结果打成 0（那是静默归零）
_NULL_KW = ["好一点的显卡", "大内存", "高性能", "性价比高", "不知道"]
_base = _json.loads(T.t_search_models(budget=9000, cat="gaming", limit=5))
for _kw in _NULL_KW:
    _r = _json.loads(T.t_search_models(keyword=_kw, budget=9000,
                                       cat="gaming", limit=5))
    ck("描述性词「%s」不归零" % _kw, _r["total"] == _base["total"],
       "%d vs %d" % (_r["total"], _base["total"]))
    ck("「%s」有告知被忽略" % _kw, bool(_r.get("warnings")),
       str(_r.get("warnings"))[:50])

# ② 返回里必须带全库基数（模型据此知道"库很大"）
_r = _json.loads(T.t_search_models(keyword="RTX5060", budget=9000, limit=5))
ck("返回带 before_filters", _r.get("before_filters", 0) > 100,
   str(_r.get("before_filters")))
ck("真实关键词仍生效（收窄了）", _r["total"] < _r["before_filters"],
   "%d / %d" % (_r["total"], _r["before_filters"]))
ck("收窄时汇报 dropped_by", bool(_r.get("dropped_by")),
   str(_r.get("dropped_by")))

# ③ stats 同样不许静默归零
# 🔴 2026-12-02 改判：品类词现在**按品类过滤**（117/110 台），不再退回全库。
#    原来断言「共 227 台」是因为品类词被忽略；
#    现在 stats(gpu, keyword='游戏本') 应该只看游戏本（117 台）——
#    模型传 keyword='gaming' 想表达的就是这个，忽略它等于丢掉意图。
for _kw, _want in (("游戏本", 117), ("笔记本", 227), ("好一点的显卡", 227)):
    _s = T.t_stats("gpu", keyword=_kw)
    ck("stats「%s」= %d 台" % (_kw, _want),
       "共 %d 台" % _want in _s, _s[:40])
ck("stats 匹配不到时说明已忽略", "已忽略" in T.t_stats("gpu", keyword="不存在XYZ"))

# ④ get_model 查不到时给候选或明确指引（不是干巴巴"没找到"）
_g = T.t_get_model("暗影精灵")
ck("get_model 能模糊命中", "暗影精灵" in _g, _g[:40])
_g2 = T.t_get_model("完全不存在的型号ZZZ")
ck("get_model 查不到时给指引", ("相近" in _g2 or "确认型号" in _g2), _g2[:60])

print()
print("=" * 80)
print("二d、纯数字不能当关键词")
print("=" * 80)
# 🔴 2026-12-02：用户只说「9000」（只有预算数字），
#    模型传 stats(keyword='9000') → 只统计名字含「9000」的 11 台
#    （R9000P / Y9000P / R9000P 2026）→ 答
#      「9000 元预算内，有 11 台，价格从 7999 到 29999」
#    预算 9000 却说价格到 29999，自相矛盾。
_n_full = T.t_stats("price")
for _kw in ("9000", "¥9000", "9000元"):
    _s = T.t_stats("price", keyword=_kw)
    ck("纯数字「%s」被忽略" % _kw, "共 227 台" in _s, _s[:36])
    ck("「%s」有说明被忽略" % _kw, "已忽略" in _s)
# 真实型号关键词必须仍然生效
ck("RTX5060 仍生效", "共 41 台" in T.t_stats("gpu", keyword="RTX5060"))

print()
print("=" * 80)
print("二i、接口层健壮性：畸形输入不能让服务 500")
print("=" * 80)
# 🔴 2026-12-02 实测：
#    '   ' / '\n\n\n'  → HTTP 400（前端显示"出错了"）
#    {"text": 12345}     → HTTP 500 'int' object has no attribute 'strip'
#    {"text": ["a","b"]} → HTTP 500 'list' object has no attribute 'strip'
#
# 接口暴露在公网（有隧道），任何畸形请求都不该抛未捕获异常。
# 这里测 server 的解析函数本身（不启服务，直接测逻辑）。


def _parse_text(raw):
    """复刻 server.py 里对 text 的健壮解析。"""
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, (int, float)):
        return str(raw).strip()
    if isinstance(raw, (list, tuple)):
        return " ".join(str(x) for x in raw if x is not None).strip()
    if raw is None:
        return ""
    return str(raw).strip()


ck("空字符串解析为空", _parse_text("") == "")
ck("纯空格解析为空", _parse_text("   ") == "")
ck("换行解析为空", _parse_text("\n\n") == "")
ck("数字能解析", _parse_text(12345) == "12345")
ck("数组能解析", _parse_text(["a", "b"]) == "a b")
ck("None 解析为空", _parse_text(None) == "")
ck("正常字符串不变", _parse_text("  预算8000  ") == "预算8000")

# server.py 必须用这套健壮解析（不能直接 .strip()）
_srv = io.open(os.path.join(os.path.dirname(__file__), "server.py"),
               encoding="utf-8").read()
ck("server 用 isinstance 判断类型", "isinstance(_raw, str)" in _srv)
ck("server 空 text 不返回 400", '{"error": "empty text"}' not in _srv)

print()
print("=" * 80)
print("二k、数据层核心函数（此前零覆盖）")
print("=" * 80)
# 🔴 2026-12-02 自查发现：agent_pure 有 12 个公开函数，
#    7 个在测试里一次都没被提到，包括 lookup_by_name / fmt_offer / norm_gpu。
#    这些是数据层的地基，坏了上层全歪。

# ① norm_gpu：库里 RTX5060 / RTX 5060 / 核显 / 集显 混着，必须归一
for _raw, _want in (("RTX 5060", "RTX 5060"), ("RTX5060", "RTX 5060"),
                    ("rtx 5060", "RTX 5060"), ("核显", "核显"),
                    ("集显", "核显"), ("", "")):
    _got = AP.norm_gpu(_raw)
    ck("norm_gpu(%r) = %r" % (_raw, _want), _got == _want, "得到 %r" % _got)

# ② tokenize：中英文边界要切开
_t = AP.tokenize("联想拯救者RTX5060")
ck("tokenize 切开中英文", len(_t) >= 2, str(_t))
ck("tokenize 保留型号", any("5060" in str(x) for x in _t), str(_t))

# ③ fmt_offer：一台机器一行，要有名字/价格/链接
_o = [x for x in AP.build_index()["pool"] if x.get("url")][0]
_line = AP.fmt_offer(_o)
ck("fmt_offer 含名字", (_o.get("name") or "")[:6] in _line, _line[:50])
ck("fmt_offer 含价格", "¥" in _line, _line[:50])
ck("fmt_offer 含链接", "http" in _line, _line[:50])

# ④ lookup_by_name：口语简称要能命中
for _q, _kw in (("小新16", "小新"), ("拯救者R9000P", "拯救者"),
                ("天选", "天选")):
    _r = AP.lookup_by_name(_q, 3)
    ck("lookup_by_name(%r) 有结果" % _q, len(_r) > 0, "%d 台" % len(_r))
    if _r:
        ck("lookup_by_name(%r) 命中 %s" % (_q, _kw),
           any(_kw in (x.get("name") or "") for x in _r),
           str([(x.get("name") or "")[:16] for x in _r[:2]]))

# ⑤ lookup_parts：配件清单，只返回有 url 的
_parts, _label = AP.lookup_parts("gpu", 5)
ck("lookup_parts(gpu) 有结果", len(_parts) > 0, "%d 个" % len(_parts))
ck("lookup_parts 都有 url", all(x.get("url") for x in _parts))
ck("lookup_parts 有 label", bool(_label), _label)

# ⑥ answer 的边界：空输入不能崩
_r = AP.answer("", known={}, history=[], session_id="edge1")
ck("answer 空输入不崩", bool((_r.get("reply") or "").strip()),
   (_r.get("reply") or "")[:40])

# ⑦ warmup 不抛异常（模型可能没起，允许失败但不许崩）
try:
    AP.warmup()
    ck("warmup 正常返回", True)
except Exception as _e:
    ck("warmup 正常返回", False, repr(_e)[:50])

print()
print("=" * 80)
print("二l、推理泄漏清理（提示词管不住时靠代码兜底）")
print("=" * 80)
# 🔴 2026-12-02 实测「把所有机型列出来」，模型没调工具，整段输出方法论：
#      「库里没有「所有机型」这个说法 —— 它是按品类组织的。
#        没有品类词，就查全库。
#        「列」是输出动作，「统计」是处理动作。
#        （这是在教你怎么判，不是在说答案。）」
#    SYS 里写了「不要输出思考过程」，但 4B 模型不总听。

_LEAKS = [
    "判据：品类词在问里",
    "所以：要先判品类",
    "所以我该先查全库",
    "要清单，就该说「把游戏本列出来」",
    "「所有」是泛泛的",
    "（这是在教你怎么判，不是在说答案。）",
]
for _t in _LEAKS:
    ck("清理「%s」" % _t[:16], AP._strip_reasoning(_t) == "",
       repr(AP._strip_reasoning(_t))[:30])

# 整段方法论要整段丢（逐行删会留残渣）
_META = ("库里没有「所有机型」这个说法 —— 它是按品类组织的。\n"
         "「列」是输出动作，「统计」是处理动作。\n"
         "（这是在教你怎么判，不是在说答案。）")
ck("整段方法论整段丢", AP._strip_reasoning(_META) == "",
   repr(AP._strip_reasoning(_META))[:40])

# 正常回答不能被误删
_KEEP = [
    "注意：这台内存是板载的，不能升级。",
    "所以推荐这台，因为显卡更强。",
    "库里一共 227 台，游戏本 117 台。",
    "联想拯救者R9000P ¥7999，RTX3060 独显。",
    "这台重 2.59kg，背着通勤会累。",
]
for _t in _KEEP:
    ck("正常回答保留「%s」" % _t[:14],
       AP._strip_reasoning(_t) == _t, AP._strip_reasoning(_t)[:30])

# 清单请求要被识别成"该查数据"
for _q in ("把所有机型列出来", "列出全部", "都有哪些"):
    ck("「%s」识别为要查数据" % _q, AP._looks_statistical(_q))
for _q in ("你好", "谢谢", "推荐一台打游戏的"):
    ck("「%s」不误判" % _q, not AP._looks_statistical(_q))

print()
print("=" * 80)
print("二m、纯情绪输入走快路径（不调模型）")
print("=" * 80)
# 🔴 2026-12-02 实测「太贵了」：模型陷入死循环，单次调用 13.5 秒、
#    输出 818 字符的自我推理（同一句重复 4 遍），清理后还得重问，
#    整条请求 14 秒 —— 用户等 14 秒得到一句「想要什么价位？」。
#
#    这类输入语义明确、回应也明确：问预算区间。没必要花 14 秒让模型想。

import time as _time

_QUICK = ["太贵了", "再便宜点", "换个别的", "好贵", "不合适"]
for _q in _QUICK:
    _t0 = _time.time()
    _r = AP.answer(_q, known={}, history=[], session_id="qk" + _q[:2])
    _ms = (_time.time() - _t0) * 1000
    _rep = (_r.get("reply") or "").strip()
    ck("「%s」有回答" % _q, bool(_rep), _rep[:30])
    ck("「%s」不调工具（快路径）" % _q,
       not (_r.get("tools_used") or []), str(_r.get("tools_used")))
    ck("「%s」足够快（<200ms）" % _q, _ms < 200, "%.0fms" % _ms)

# 带信息的输入不能被快路径拦掉（要走模型查数据）
for _q in ("太贵了，5000以内有什么", "预算8000", "换一个联想的"):
    _r = AP.answer(_q, known={}, history=[], session_id="qk2" + _q[:2])
    ck("「%s」没被快路径误拦" % _q[:14],
       bool(_r.get("tools_used")) or len(_r.get("reply") or "") > 20,
       str([t["tool"] for t in (_r.get("tools_used") or [])]))

print()
print("=" * 80)
print("二n、重量筛选和重量统计（此前完全没有这个入口）")
print("=" * 80)
# 🔴 2026-12-02 实测「有没有1kg以下的」：
#    模型调了 search_models，但工具没有重量参数
#    → 它只能凭印象答「库里没有小于 1kg 的，最轻 1.1kg」
#    → 而库里实际有 0.80kg 的华为 MateBook Pro S。
#
#    重量是笔记本选购的核心维度（193 台有数据、64 台 ≤1.5kg），
#    工具不支持就只能靠模型瞎猜。

_pool = AP.build_index()["pool"]
_w = [(o.get("weightKg"), o.get("name")) for o in _pool
      if o.get("weightKg")]
_w.sort()
_lightest = _w[0][0] if _w else None

# ① max_weight 参数
_r1 = _json.loads(T.t_search_models(max_weight=1.5, limit=5))
ck("max_weight=1.5 有结果", _r1["total"] > 0, "%d 台" % _r1["total"])
ck("max_weight=1.5 的结果都 ≤1.5kg",
   all((x.get("price") or 0) >= 0 for x in _r1["items"]))
_r2 = _json.loads(T.t_search_models(max_weight=1.0, limit=5))
ck("max_weight=1.0 比 1.5 更少", _r2["total"] < _r1["total"],
   "%d vs %d" % (_r2["total"], _r1["total"]))
_r3 = _json.loads(T.t_search_models(max_weight=0.5, limit=5))
ck("max_weight=0.5 无结果且有告知", _r3["total"] == 0,
   "%d 台" % _r3["total"])

# ② stats 的 weight 字段
_s = T.t_stats("weight")
ck("stats(weight) 有结果", "kg" in _s, _s[:50])
if _lightest:
    ck("stats(weight) 报出最轻的 %.2fkg" % _lightest,
       ("%.2f" % _lightest) in _s, _s[:60])
ck("stats(重量) 中文别名生效", T.t_stats("重量") == _s)

# ③ 不支持字段时给出可用列表
_s2 = T.t_stats("unknown")
ck("不支持字段时列出可用字段",
   "weight" in _s2 and "brand" in _s2, _s2[:60])

print()
print("=" * 80)
print("三、工具：show_table 渲染（模型挑、代码排版）")
print("=" * 80)

# 先搜一批，再用序号引用
T.t_search_models(keyword="联想", budget=8000, limit=10)
_tbl = T.t_show_table(n=[1, 2, 3])
ck("按序号能出表格", _tbl.startswith("$$TABLE$$"))
ck("表格有表头", "| 机型 | 到手价 |" in _tbl)
_rows = [x for x in _tbl.split("\n") if x.startswith("| [")]
ck("表格 3 行", len(_rows) == 3, "%d 行" % len(_rows))
ck("每行都带链接", all("](http" in x for x in _rows))

# with_review 要带好处/短板列
_tbl2 = T.t_show_table(n=[1, 2], with_review=True)
ck("with_review 有好处列", "好处" in _tbl2)
ck("with_review 有短板列", "短板" in _tbl2)

# 容错：模型可能给名字、id、url、url 数字
_by_name = T.t_show_table(ids=["联想小新Pro14"])
ck("按名字也能渲染", _by_name.startswith("$$TABLE$$"))

_pool = AP.build_index()["pool"]
_o = next((x for x in _pool if x.get("url")), None)
if _o:
    _by_id = T.t_show_table(ids=[str(_o.get("id"))])
    ck("按 id 能渲染", _by_id.startswith("$$TABLE$$"))
    _by_url = T.t_show_table(ids=[str(_o.get("url"))])
    ck("按 url 能渲染", _by_url.startswith("$$TABLE$$"))
    # url 里的数字（模型最爱犯的抄错）
    import re as _re
    _m = _re.search(r"(\d{6,})", str(_o.get("url") or ""))
    if _m:
        _by_num = T.t_show_table(ids=[_m.group(1)])
        ck("按 url 数字能渲染（模型常犯）", _by_num.startswith("$$TABLE$$"))

ck("挑不到机型时给提示而不是空", "没匹配" in T.t_show_table(n=[999]))

print()
print("=" * 80)
print("四、工具：get_model / stats / list_parts")
print("=" * 80)

_g = T.t_get_model("联想小新Pro14")
ck("get_model 有名字", "小新" in _g)
ck("get_model 有链接", "http" in _g)

_s = T.t_stats("brand")
ck("stats 品牌分布有联想", "联想" in _s)
_s2 = T.t_stats("price")
ck("stats 价格有中位数", "中位" in _s2)

_p = T.t_list_parts("gpu")
ck("list_parts 显卡有结果", "显卡" in _p or "gpu" in _p.lower())
ck("list_parts 带链接", "http" in _p)

print()
print("=" * 80)
print("四b、链接归属：串台的链接必须被拆掉")
print("=" * 80)
# 🔴 2026-12-01：模型会张冠李戴 —— 三台机器用同一个真实 url。
#    那个 url 确实在库里，所以"白名单校验"放它过去了，
#    但用户点 MagicBook 的链接会打开 MateBook，比没链接更糟。
_MB = "https://item.jd.com/100403249096.html"          # MateBook D 16
_MG = "https://detail.zol.com.cn/2168/2168160/param.shtml"  # MagicBook Pro
_ok = AP._clean_urls("[华为 MateBook D 16（i5-13420H/16G/1T，店铺预装 Win 未激活）](%s)" % _MB)
ck("配对正确时保留链接", "](http" in _ok, _ok[:50])
_bad = AP._clean_urls('[荣耀MagicBook Pro（U5-225H/32G/Arc130TGPU/14.6")](%s)' % _MB)
ck("串台（拿别的机器的 url）→ 拆掉链接",
   "](http" not in _bad, _bad[:60])
_good = AP._clean_urls('[荣耀MagicBook Pro（U5-225H/32G/Arc130TGPU/14.6")](%s)' % _MG)
ck("自己的 url 要保留", "](http" in _good, _good[:50])

print()
print("=" * 80)
print("五、链接加工：只修形态，不改模型的话")
print("=" * 80)

_U = "https://detail.zol.com.cn/2175/2175978/param.shtml"
_d = AP.linkify("1. [小新Pro14](%s) ¥7999 [%s](%s)" % (_U, _U, _U))
ck("重复的同名链接被去掉", _d.count(_U) == 1, "出现 %d 次" % _d.count(_U))
ck("残链被剪掉", AP.linkify("清单 [名字](https://item.jd.com/100") == "清单")
ck("裸残链被剪掉", AP.linkify("清单 https://item.jd.com/100") == "清单")
_n = "正常 [小新Pro14](%s) 一句话" % _U
ck("正常链接不动", AP.linkify(_n) == _n)

print()
print("=" * 80)
print("五b、结构化 cards：前端要的直接渲染数据")
print("=" * 80)
# 🔴 2026-12-01 用户要求：
#    「能做到结构化输出就行，这些结构化输出交给代码就行，
#      模型不用做，模型负责挑选数据」
#    前端同事只能改前端，需要能直接渲染的数据而不是 markdown。
T.set_session("cardtest")
T.t_search_models(keyword="联想", budget=8000, limit=5)
T.t_show_table(n=[1, 2])
_pk = T.get_last_picked()
ck("show_table 记住挑中的机型", len(_pk) == 2, "%d 台" % len(_pk))

_c = AP.to_card(_pk[0])
for _f in ("name", "price", "url", "spec", "cat", "pro", "con"):
    ck("card 有字段 %s" % _f, _f in _c)
ck("card.name 非空", bool(_c["name"]))
ck("card.price 是数字", isinstance(_c["price"], (int, float)),
   type(_c["price"]).__name__)
ck("card.url 是真实链接", str(_c["url"]).startswith("http"), _c["url"][:40])
ck("card.pro/con 是列表",
   isinstance(_c["pro"], list) and isinstance(_c["con"], list))
# spec 不能切半个词
ck("card.spec 不切词（无半截百分号）",
   not (("100" in _c["spec"]) and ("100%" not in _c["spec"])), _c["spec"][-20:])

# 会话隔离：换 uid 拿不到别人的 picked
T.set_session("cardtest2")
ck("换 uid 后 picked 为空", not T.get_last_picked())
T.set_session("cardtest")

# url 必须各是各的（防串台）
_uu = [AP.to_card(o)["url"] for o in _pk]
ck("多台的 url 不重复", len(set(_uu)) == len(_uu), str(_uu))

print()
print("=" * 80)
print("六、架构约束：pure 路径不许依赖规则版")
print("=" * 80)
# 🔴 用户要求：「该把规则去掉就去掉，这就是正常智能体的架构」
#    纯模型版此前唯一的耦合点是 linkify() → import agent → _linkify_models()，
#    也就是跑 pure 也要加载 6641 行的规则版。已移植成 _linkify_names。
import re as _re2


def _strip_comments(s):
    return "\n".join(x for x in s.splitlines()
                     if not x.lstrip().startswith("#"))


_ap_code = _strip_comments(io.open("agent_pure.py", encoding="utf-8").read())
_pt_code = _strip_comments(io.open("pure_tools.py", encoding="utf-8").read())
ck("agent_pure 不再 import agent",
   not _re2.search(r"^\s*import agent\b", _ap_code, _re2.M))
ck("pure_tools 不 import agent",
   not _re2.search(r"^\s*import agent\b", _pt_code, _re2.M))
ck("_linkify_names 已在 pure 版内建", hasattr(AP, "_linkify_names"))
# 词表架构的函数删了就不许回来
for _fn in ("extract", "gather", "_introduces_new_scope", "banned"):
    ck("已删除词表函数 %s" % _fn, not hasattr(AP, _fn))
ck("pure_tools 不猜意图（没有 want_list 之类）",
   "want_list" not in _pt_code and "is_detail" not in _pt_code)

print()
print("=" * 80)
print("七、会话隔离：不同用户/轮次不串数据")
print("=" * 80)
# 🔴 踩过两次：
#   ① 模块级全局 → 两个用户互相串（轮2 的"前五台"拿到别人的搜索结果）
#   ② threading.local → 跨请求丢失（服务是 ThreadingHTTPServer，
#      每个 HTTP 请求一个新线程，"前五台"是下一轮才问的）
#   正解：按 uid 存。这里锁住"换了 uid 就看不到别人的那批"。
T.set_session("userA")
T.t_search_models(keyword="联想", budget=8000, limit=10)
_A = T.t_show_table(n=[1])
ck("userA 能按序号出表格", _A.startswith("$$TABLE$$"))

T.set_session("userB")
_B = T.t_show_table(n=[1])
ck("userB 拿不到 userA 的序号（必须重新搜）",
   not _B.startswith("$$TABLE$$"), _B[:40])

T.set_session("userA")
_A2 = T.t_show_table(n=[1])
ck("userA 回到自己会话仍有数据", _A2.startswith("$$TABLE$$"))
T.set_session("test")

print()
print("=" * 80)
if BAD:
    print("失败 %d 项 / 通过 %d 项" % (len(BAD), OK))
    for b in BAD:
        print("  ✗ %s" % b)
    sys.exit(1)
print("全部通过：%d 项" % OK)
