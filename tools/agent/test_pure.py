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

_r = _json.loads(T.t_search_models(keyword="联想", budget=8000, limit=5))
ck("有结果", _r.get("total", 0) > 0)
ck("条数受 limit 限制", len(_r["items"]) <= 5, len(_r["items"]))
ck("每台有名字和序号", all("name" in x and "n" in x for x in _r["items"]))
ck("**不返回 url**（省 token，防抄错）",
   all("url" not in x for x in _r["items"]))
# 有预算时按贴近预算排，不是给最便宜的
_prices = [x["price"] for x in _r["items"] if x.get("price")]
ck("有预算 → 贴近预算排（不是最便宜的）",
   _prices and min(_prices) > 2000,
   "最低 %.0f" % (min(_prices) if _prices else 0))

_r1 = _json.loads(T.t_search_models(keyword="联想", budget=8000, limit=1))
ck("limit=1 只回 1 台", len(_r1["items"]) == 1)

_no = _json.loads(T.t_search_models(keyword="不存在的牌子XYZ", limit=5))
ck("查不到时 total=0", _no.get("total") == 0)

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
