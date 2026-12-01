# -*- coding: utf-8 -*-
"""意图层 · 规则与模型的协作（2026-11-13）

## 这件事为什么必须做

`agent.classify_intent` 用约 155 条词表判断用户想干什么。
在**配合词表写的测试集**上接近 100%，但换成真人说话：

    规则 22/47 = 47%
    模型 44/47 = 94%

同一批 47 句真人说法，差距是 47 个百分点。
规则错的方式很说明问题：**25 条错里 14 条被判成 unknown** ——
它不是在"判错方向"，是**根本不知道用户在说什么**。
`unknown` 的后果是系统反问一句，用户会觉得这机器听不懂人话。

而用户怎么说话是完全开放的：
  「能撑四年不」「散热行不行」「这价格劝退」「六七千的有什么」
  「我改主意了，要台式的」「最好轻一点」
这些都不是"词表漏了一个词"，是**说法本身就无边**。
所以这一层不能靠穷举。

## 但为什么要"协作"而不是"全交给模型"

三个硬理由：

1. **0.23 秒 × 每轮**。规则 0.0007 秒。用户每句话都等 0.2 秒，
   在连续追问时会明显感觉到"卡"。规则能秒答的先秒答。
2. **模型会不稳定**。同一个输入今天对明天可能不对。
   而 `unknown` 触发反问、`ask_current` 触发追问，这些动作直接影响体验，
   不能靠一个概率性判断反复横跳。
3. **有些判断规则比模型更可靠**。实测模型的系统性偏向是
   "把任何'要个什么'读成不要这台"（8 条里错 7 条都倒向 refuse_switch）。
   涉及配置和偏好的（要32G/要独显/要台式）规则反而判得准。

## 协作判据：什么时候信规则，什么时候问模型

信规则的情况（规则给出**明确的**意图，且不是 unknown）：
  · 规则说 ask_current 且命中了实义词（屏幕/保修/多重…）而不是只命中"这个"
  · 规则说 refuse_switch 且带明确否定词
  · 规则说 list_others（这是个非常特定的句式，几乎不会误判）

问模型的情况：
  · 规则答 unknown —— **这是主要场景**，占规则错误的大头
  · 规则只靠"这个/它"这类纯指代词判的 ask_current —— 这类最脆

🔴 一条硬线不变：**模型只在意图层说话，不许碰数字和排序。**
   `classify_intent` 的输出决定"走哪个分支"，不决定"推荐哪台"。

## 用法

    from intent_layer import classify
    intent, why = classify("散热行不行", focus="thin-wujie14x")
"""
import json
import os
import re
import sys

# 🔴 2026-11-26 加：**强制 stdout/stderr 用 UTF-8**。
#    Windows 控制台默认 GBK，打印 ⚠️/✓/✗ 这类字符会 UnicodeEncodeError 直接崩。
#    实测：server.py 第 588 行的 ⚠️ 导致服务起不来。
#    不依赖外部 PYTHONIOENCODING 环境变量，在代码里写死。
#    errors="replace" 是双保险 —— 宁可显示成 ? 也不能让脚本崩。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass




# 「"在问这一面"的硬证据」—— 有它们，句子的主语只能是当前这台。
#
# 🔴 2026-11-13 深夜启用（原来只定义、从未被读到 —— 死代码）：
#    追问路由体检抓到「能跑 PS 吗」：模型判 state_new_need（"他要一台能跑 PS 的"），
#    但这句在**问当前这台能不能跑 PS**，没有"给我换一台"的意思。
#    这正是本文件开头第 3 条写的模型系统性偏向：
#      "把任何'要个什么'读成不要这台"（实测 8 条里错 7 条都倒向 refuse_switch）。
#
# 🔴 但「合适/适合/值」这几个**必须排除**（2026-11-13 深夜回归时踩到）：
#    「这台合适吗」  = 在问（疑问形态）→ 该判 ask_current
#    「这台不合适」  = 下结论说不要（陈述形态）→ 该判 refuse_switch
#    同一个词两种用法，靠词本身分不开，靠**句子形态**才分得开。
#    把它放进锚点，就会把模型判对的「这台不合适」纠正成"在问" ——
#    实测立刻让 test_intent 掉回 72/74。
#    ⇒ 锚点只收**纯对象名词**（屏幕/多重/散热/保修…）和**纯能力词**（能跑/能撑），
#      不收任何带褒贬方向的判断词。判断方向交给模型，锚点只负责"主语是谁"。
# 🔴🔴 2026-11-26 大修：**拆掉「属性名词」和「用途词」，只留疑问形态词。**
#
#    事故：对抗测试发现规则否决层改坏了 21 条（模型裸准确率 86.0%，
#    否决后掉到 72.7%），其中 12 条是同一个原因。
#
#    原定义混进了"屏幕/续航/打游戏/电池/散热/键盘/接口/重量/多重/保修/价格"
#    这些**可以作为要求对象的词**。于是：
#        「主要是打游戏」→ 有锚点"打游戏"，没祈使动词 → 判成"在问当前这台"
#        「续航要长」    → 有锚点"续航"                 → 判成"在问当前这台"
#        「屏幕要好点的」→ 有锚点"屏幕"                 → 判成"在问当前这台"
#    但这些都是**提要求**（加条件），不是问当前这台的细节。
#
#    根因：原注释说「有硬锚点且无新条件动词 → 主语只能是当前这台」，
#    隐含假设"没有祈使动词 = 不是在提要求"。中文里这假设不成立 ——
#    提要求有大量非祈使形态（主要是X / 要X / 得X / X点）。
#
#    修法：_HARD_ANCHOR 只保留**疑问形态的标志词**。
#    这些词本身就是"在疑问"的信号（"能跑吗""够用吗"），
#    而不是"某个话题"，所以不会误伤要求句。
# ── analyze 的「统计动作」判据（**唯一来源**）──
#
# 🔴🔴 2026-11-26：这个正则原来**写了两份**（model_route 和 classify 各一份）。
#    我改了第一份、漏了第二份，结果「最便宜的是哪台」被第二处又否决回 state_range。
#    现在抽成模块级常量，两处共用 —— 下次只改这里。
#
# 覆盖五类统计动作：
#   计数  多少台 / 几台 / 有几个 / 有多少 / 几款
#   聚合  平均 / 中位数
#   分布  分布 / 占比
#   分组  各品牌 / 各品类 / 按品牌
#   排行  排行 / 排名 / 一共 / 总共 / 加起来
#   极值  最便宜 / 最贵 / 最强 / 最轻 / 最重 / 最高 / 最低 / 最划算
#
# ⚠️ 极值为什么算统计动作：
#    analyze.py 的 top/bottom 返回的就是**具体机器**（带型号和值），
#    不是一堆数字。所以「最便宜的是哪台」走 analyze 是对的。
#    （SYS_TMPL 里原写「哪个最便宜 → state_range」是错的，已改）
_STAT_PAT = (
    r"多少台|几台|平均|中位数|分布|各品牌|各品类|按品牌|"
    r"排行|排名|占比|统计|一共|总共|加起来|"
    r"最便宜|最贵|最强|最轻|最重|最高|最低|最大|最小|"
    r"性价比最高|最划算|"
    r"哪个.{0,4}(最|牌)|哪台.{0,2}最|"
    r"有几个|有多少|多少个|几款|"
    # 🔴 2026-11-30：**补上实测漏掉的统计问法**（163 条保持集里 2 条被误判）。
    #
    #    「销量最好的是哪个」   gold=analyze → 被判成 state_range
    #    「整体价格区间是多少」  gold=analyze → 同上
    #
    #    这两句都是**在问全库统计量**，只是没用「几台/平均」这类词。
    r"销量|卖得最好|卖最好|最畅销|"
    r"价格(区间|范围|跨度|分布)|区间|跨度|"
    r"价位(区间|范围|分布)"
)

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import agent  # noqa: E402

_CACHE = {}
_MODEL_DEAD = [False]

# 模型的七类，和 agent 的常量对齐（不许各写一遍 —— 宪法第 9 条）
_LABEL_MAP = {
    "ask_current": agent.INTENT_ASK_CURRENT,
    "refuse_switch": agent.INTENT_REFUSE_SWITCH,
    "state_range": agent.INTENT_STATE_RANGE,
    "state_new_need": agent.INTENT_STATE_NEW_NEED,
    "list_others": agent.INTENT_LIST_OTHERS,
    "analyze": agent.INTENT_ANALYZE,
    "unknown": agent.INTENT_UNKNOWN,
}

SYS_TMPL = """判断用户这句话在挑电脑时想干什么。只输出 JSON：
{{"intent":"...","topic":"...","fit":true|false}}

intent 七选一：
ask_current=问这台细节 | refuse_switch=不要这台 | state_range=说价位品类范围
analyze=问全库统计量 | state_new_need=加条件 | list_others=要剩余清单 | unknown=没说清

topic 十一选一：service screen keyboard noise build weight battery price config pros_cons none

fit：**只有 intent=ask_current 时才可能为 true**（拿用途问这台行不行）。
     其他情况一律 false —— 提需求/说范围/换台/统计都不是"问这台能不能干"。
     注意 intent 字段只能填上面七个值之一，不要填 "fit"。

易混：
· 换一台=refuse_switch；换个32G的=state_new_need
· 有别的颜色吗/充电快吗/保修几年 → ask_current
· 多重啊/散热行不行 → ask_current + 对应 topic
· 这个价算什么水平 → ask_current+price
· 哪个最便宜/性能最强 → analyze（极值查询，analyze 的 top/bottom 会给具体机器）
· 只有价位没有疑问词（8000以内/五六千）→ state_range
· 拿不准不要选 ask_current

{ctx}"""


def _ctx_of(focus):
    """把当前讨论的机器写进 prompt。

    🔴 必须给具体信息：模型判断"他是不是在问这台"需要知道"这台"是什么。
       实测不给上下文时，"这个机器怎么样"这种句子模型全判错 ——
       它不知道"这个"指什么。给了之后从 75% 升到 90%。
    """
    if not focus:
        return "（当前没有在讨论任何机器）"
    try:
        o = agent.core.get_offer(focus) or {}
    except Exception:
        return "（当前讨论：%s）" % focus
    if not o:
        return "（当前讨论：%s）" % focus
    return "当前正在讨论这台：%s，%s，到手 %s 元" % (
        o.get("name"), o.get("spec"), o.get("price"))


_TOPICS = {"service", "screen", "keyboard", "noise", "build", "weight",
           "battery", "price", "config", "pros_cons", "none"}


def _extract_json(text):
    """从模型输出里提取 JSON 对象。支持"思维链 + JSON"混合输出。

    🔴 2026-11-17 新增（配合思维链蒸馏）。

    三种输出形态都要能吃：

      ① 纯 JSON（现在的行为）
         {"intent":"ask_current","topic":"screen","fit":false}

      ② 思维链 + JSON（训练后模型会给的）
         用户在问屏幕细节 → ask_current + topic=screen
         {"intent":"ask_current","topic":"screen","fit":false}

      ③ 带 markdown 代码块
         ```json
         {"intent":"ask_current",...}
         ```

    做法：从后往前扫描 `{`，逐个尝试解析到匹配的 `}`。
    找到第一个能解析成 dict 的就返回 —— 从后往前是因为
    **最终答案通常在最后**（思维链在前）。

    解析不出来返回 None，调用方按"模型失败"处理（降级到规则）。
    """
    if not text:
        return None
    s = str(text)
    # 从后往前找 `{`
    end = len(s)
    while True:
        i = s.rfind("{", 0, end)
        if i < 0:
            return None
        # 从 i 开始找匹配的 `}`（简单括号计数，不处理字符串内的括号 ——
        # 路由输出里不会有字符串内含 `}` 的情况）
        depth = 0
        for j in range(i, len(s)):
            if s[j] == "{":
                depth += 1
            elif s[j] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(s[i:j + 1])
                        if isinstance(obj, dict):
                            return obj
                    except Exception:
                        pass
                    break
        end = i          # 这个 `{` 不行，继续往前找


def _analyze_veto_label(t, has_stat):
    """模型判 analyze 时，该不该否决？返回 (label, why)。

    🔴 2026-12-01：**这个判断以前在两个地方各写了一遍**
    （model_route L393 和 classify L1118），改一份漏一份。
    实测代价：只改了 classify 那份，「这个价格的机器有什么」仍然错。
    统一到这里，两处都调用。

    返回 None 表示不否决（保留 analyze）。
    """
    # 「这个价 / 这台 / 它」不一定是"指着当前这台"：
    #   「这个价在市场上算什么水平」→ 问当前这台 → ask_current
    #   「这个价格的机器有什么」  → 问价位段范围 → state_range
    _about_current = re.search(r"这个价|这台|它|该机|这款", t)
    if not _about_current and has_stat:
        return None
    if _about_current:
        _PRICE_LEVEL = re.search(
            r"算什么|什么水平|怎么样|划算|贵不贵|值不值|合理|值得买|"
            r"在市场上|性价比", t)
        _RANGE_SUBJ = re.search(
            r"(机器|机型|笔记本|本子|电脑|产品)\s*有|有什么|有哪些|能买|"
            r"可选|哪几款|几款|都能买", t)
        if _RANGE_SUBJ and not _PRICE_LEVEL:
            return (agent.INTENT_STATE_RANGE,
                    "model:analyze(analyze否决-问价位段范围)")
        return (agent.INTENT_ASK_CURRENT,
                "model:analyze(analyze否决)")
    return (agent.INTENT_STATE_RANGE,
            "model:analyze(analyze否决)")


def model_route(text, focus=None):
    """问模型，**一次推理出全部路由决策**。

    返回 dict：{"intent": 常量, "topic": str, "fit": bool, "why": str}
    任何异常都降级：intent=unknown、topic/fit 交给规则兜底（宁可反问）。

    🔴 为什么是"一次出三个"而不是三张词表各问一次：
       模型 0.23 秒/次。追问主题、匹配度、主意图原本是三条独立路由，
       若各调一次模型，每轮 0.7 秒，追问会明显卡顿。
       合并进同一次推理后，**调用次数不增**，路由覆盖面扩大三倍。
       这就是"模型为主"的可行形态 —— 不是把规则逐条换成模型调用，
       而是把三条路由合并成一次结构化输出。
    """
    key = ((text or "").strip(), focus or "")
    if key in _CACHE:
        return _CACHE[key]
    if _MODEL_DEAD[0]:
        res = {"intent": agent.INTENT_UNKNOWN, "topic": None, "fit": None,
               "why": "model:不可用（已降级）", "ok": False}
        _CACHE[key] = res
        return res
    sysmsg = SYS_TMPL.format(ctx=_ctx_of(focus))
    try:
        # 🔴🔴 2026-11-22：num_predict 从 120 提到 **400**。
        #
        #    这是**思维链训练和推理预算的冲突**，实测代价很严重：
        #
        #    v3 模型（带 CoT 训练）对「好的」的输出：
        #      「「好的」是同意，不是换台。判据：**只有出现否定/拒绝/换台动词
        #        才算 refuse_switch**。「好的」没有否定也没有换台，只是个应答。
        #        ⚠️ 陷阱：「好的，我拿去试」里的「拿去试」是动词，但整句没有
        #        「不行/算了/换」，所以还是 ask_current。…」
        #      ← **200 token 用完了，JSON 一个字没输出**
        #
        #    训练集里思维链中位 52 token、90 分位 107 token，
        #    加 JSON（约 30 token）= 82~137 token。
        #    **120 预算在 90 分位样本上必然截断** → JSON 出不来 → 解析返回 None
        #    → 被当成"模型失败"→ 降级到纯规则。
        #
        #    教训：**训练数据加了思维链，推理预算必须同步放大**。
        #    这两个参数是绑定的，改一个不改另一个会让模型"学了但用不出来"。
        #
        #    ⚠️ 代价：单次推理从约 0.2 秒涨到约 0.5 秒（CoT 本身就要算）。
        #       但 `_extract_json` 从后往前找 JSON，所以即使模型只输出
        #       思维链没有 JSON，也能正确判定为失败并降级 —— 不会更糟。
        out = agent.chat([{"role": "system", "content": sysmsg},
                          {"role": "user", "content": (text or "").strip()}],
                         fmt="json", num_predict=400, temperature=0)
        # 🔴 2026-11-17：解析从「严格 json.loads 整段」改成「提取最后一个 JSON」。
        #
        #    为什么必须改：训练数据要带**思维链**（见 docs/归档-20261117/
        #    思维链蒸馏.md）。带了 CoT 之后模型输出长这样：
        #
        #      用户说「限电500W」→ 这是在补充条件，不是问电池
        #      {"intent": "state_new_need", "topic": "none", "fit": false}
        #
        #    `json.loads` 对整段解析必然抛异常 → 被当成"模型失败" →
        #    整个模型路由降级成纯规则。**训练了却用不上**。
        #
        #    做法：从后往前找第一个能解析的 `{...}` 块。
        #    这样纯 JSON 输出（现在的行为）和 CoT+JSON 输出都能吃。
        d = _extract_json(out)
        if d is None:
            raise ValueError("no json in output")
        lab = _LABEL_MAP.get((d.get("intent") or "").strip())
        # 🔴🔴 2026-11-26 修：**intent 非法时不要连 topic/fit 一起丢**。
        #
        #    事故：v7 对「打游戏」「写代码」「办公用的」输出
        #        {"intent": "fit", "topic": "none", "fit": true}
        #    —— intent 字段被填成了 "fit"（模型把两个字段搞混）。
        #
        #    原来这里 ok=False 会让调用方走"模型不可用，全规则降级"，
        #    把 topic 和 fit 一起丢了。但那两个字段是**合法且有用**的：
        #    fit:true 正是"在问用途匹配"的信号，规则判 ask_current 时能用上。
        #
        #    修法：intent 仍不可信（ok=False，让规则判），但保留 topic/fit。
        if lab is None:
            _t = (d.get("topic") or "").strip()
            if _t not in _TOPICS:
                _t = None
            _f = d.get("fit")
            if not isinstance(_f, bool):
                _f = None
            res = {"intent": agent.INTENT_UNKNOWN, "topic": _t, "fit": _f,
                   "why": "model:非法值 %r（保留 topic/fit）" % d.get("intent"),
                   "ok": False}
        else:
            topic = (d.get("topic") or "").strip()
            if topic not in _TOPICS:
                topic = None          # 非法主题不采信，交给词表兜底 —— 不猜
            fit = d.get("fit")
            # 🔴 2026-11-21：**analyze 意图的否决层**。
            #
            #    加 analyze 后模型把两类句子误判了（用 git 旧版对照实测）：
            #      「这个价在市场上算什么水平」旧=ask_current → 新=analyze
            #        （问的是**这一台**的价位水平，不是全库统计）
            #      「我要这个机器的升级版」旧=state_new_need → 新=refuse_switch
            #        （"升级版"不是换台 —— 这条是 SYS 改动连带影响的）
            #
            #    判据：analyze 必须有**明确的统计动作**，光有"算什么水平"
            #    这种模糊问法不算。宁可走 ask_current（有数据支撑），
            #    也不要走 analyze（会去算全库统计，答非所问）。
            _vetoed = False
            if lab == agent.INTENT_ANALYZE:
                _t = text or ""
                # 🔴🔴 2026-11-26 修：**补极值词**。
                #
                #    事故：「最便宜的是哪台」「性能最强的五台」「哪个品牌最多」
                #    模型判对 analyze，却被这里否决成 state_range。
                #    原因是关键词表里没有最便宜/最强/哪个牌子这类**极值表达**。
                #
                #    而 analyze.py 第 267-279 行明确支持 agg=top/bottom，
                #    能给出最高/最低的具体机器 —— 极值查询本来就该走 analyze。
                #
                #    另外确认过 SYS_TMPL 里原来写的「哪个最便宜 → state_range」是错的，
                #    已同步改正。
                # 🔴🔴 2026-11-26 修：**补极值词**。
                #
                #    事故：「最便宜的是哪台」「性能最强的五台」「哪个品牌最多」
                #    模型判对了 analyze，却被这里否决成 state_range。
                #    原因是关键词表里没有"最便宜/最强/哪个牌子"这类极值表达。
                #
                #    而 analyze.py 第 267-279 行明确支持 agg=top/bottom，
                #    能给出"最高/最低"的具体机器 —— 极值查询本来就该走 analyze。
                #
                #    另外：SYS_TMPL 里原来写的「哪个最便宜 → state_range」是错的，
                #    已同步改正。
                _has_stat = re.search(_STAT_PAT, _t)
                _veto = _analyze_veto_label(_t, _has_stat)
                if _veto:
                    lab = _veto[0]
                    _vetoed = True
            res = {"intent": lab, "topic": topic or None,
                   "fit": bool(fit) if fit is not None else None,
                   "why": "model:" + (d.get("intent") or "").strip()
                          + ("(analyze否决)" if _vetoed else ""), "ok": True}
    except Exception as e:
        _MODEL_DEAD[0] = True
        res = {"intent": agent.INTENT_UNKNOWN, "topic": None, "fit": None,
               "why": "model:失败 %s" % type(e).__name__, "ok": False}
    _CACHE[key] = res
    return res


def model_intent(text, focus=None):
    """兼容旧接口：只要 intent。内部走同一次调用（缓存共享）。"""
    r = model_route(text, focus)
    return r["intent"], r["why"]

# ── 纯用途短句的兜底（2026-11-26）──
#
# 背景：v7 对「写代码」「用来剪视频」「拿他打游戏」判 ask_current（错）。
#       根因是 fit 字段训练污染（intent 被填成 "fit"），数据已修但模型要重训。
#       在重训前先用规则兜住这类高频句子。
#
# 判据要**同时**满足 5 条，避免误伤「这台能写代码吗」这种真在问的：
#   ① 模型判 ask_current
#   ② 句子短（< 14 字）
#   ③ 无指代当前这台的主语（这台/它/这个/该机/这款/那台/这台机）
#   ④ 无疑问标记（吗/么/？/呢/够不够/能不能/行不行/怎么样）
#   ⑤ 匹配用途词表
_PURE_USE_PAT = (
    r"打游戏|玩游戏|游戏|剪视频|剪辑|做视频|写代码|编程|敲代码|"
    r"办公|上网课|网课|做PPT|写论文|看文献|刷剧|看电影|"
    r"修图|画图|做设计|渲染|建模|三维|开直播|直播|"
    r"跑数据|跑模型|做表格|看网页|上网|聊天"
)
_CUR_SUBJ = r"这台|这机器|这个机器|这款|这个|该机|它|那台|这机|此机"
_Q_MARK = r"吗|么[？?]?|？|\?|呢|够不够|能不能|行不行|会不会|怎么样|如何|几"


def _is_pure_use(t):
    """判断是不是「只说了用途」的短句。"""
    import re as _r
    if not _r.search(_PURE_USE_PAT, t):
        return False
    # 太长的句子不碰（里面可能有各种情况）
    if len(t) > 14:
        return False
    # 有指代当前这台的主语 → 可能在问这台
    if _r.search(_CUR_SUBJ, t):
        return False
    # 有疑问标记 → 在问
    if _r.search(_Q_MARK, t):
        return False
    return True


# ── 台式品类词兜底（2026-11-26）──
#
# v8 把「台式机」「要台式机」「桌面机行吗」「得有台式」判成 refuse_switch。
# 这几句是**首次提台式需求**（加条件），不是"不要当前这台换掉"。
#
# 为什么模型会判错：训练数据里「换个台式的」这类带"换"字的也标 state_new_need，
# 和纯"台式"句混在一起，模型学到"台式 → 倾向换台"。
#
# 规则兜底判据（要保守，别把真换台改掉）：
#   台式品类词 + 模型判 refuse_switch + **无换台动词** → state_new_need
#
#   「台式机」            → 无换台动词 → state_new_need ✓
#   「换个台式的」        → 有"换"   → 不动（refuse_switch）✓
#   「不要笔记本了，台式」 → 有"不要" → 不动 ✓
_DESKTOP_CAT = re.compile(r"台式|桌面机|主机|整机|台机")
_SWITCH_VERB = re.compile(r"换|不要|别的|其他|下一个|再来|不看|pass|算了")


_HARD_ANCHOR = (
    "够用", "够不", "能跑", "能带", "能撑", "能玩",
    "值不值", "划不划算", "撑得住",
)

# 「给新条件」的动词 —— 有这些就不是在问当前这台，而是要一台新的。
# 🔴🔴 2026-11-26 扩：补**非祈使形态**的要求表达。
#
#    原来只认祈使动词（我想/我要/给我/帮我/推荐…），
#    实测漏掉了大量真实说法：
#        「主要是打游戏」  → "主要是"不是祈使动词，但它就是用途描述
#        「续航要长」      → "要长"不是"我要"，但这是明确要求
#        「屏幕要好点的」  → "要好点的"同上
#        「用来剪视频」    → "用来"是用途
#        「得轻一点」      → "得" = 必须
#
#    这些句子模型判 state_new_need 是**对的**，因为用户确实在提需求。
#    漏认它们会导致规则把对的改错。
_NEW_COND_VERB = re.compile(
    # 祈使动词
    r"我想|我要|我想要|给我|帮我|推荐|换|找一台|来个|挑一台|再给|"
    # 用途说明
    r"主要是|主要用|主要是用|用来|用于|拿来|平时|日常|"
    # 要求形态（"要X" "得要" "最好是" "X点"）
    r"要[长短大小高低轻重好快薄厚]|得要|得[长短大小高低轻重]|"
    r"最好是|最好能|必须是|一定要|"
    r"要好|要轻|要快|要薄|要长|要能|要带|要跑|要稳|要静|要大|要小|"
    # 描述性要求（形容词 + 点/些/一点）
    r"[长短大小高低轻重好坏快薄厚][一点些]|"
    # 专业/身份
    r"专业|学的?是|做[设计视频剪辑]|搞[设计开发]")

# 「明确的否定结论」—— 这些词一出现，就是在**下判断**说这机器不行，
# 不是在问它的某一面。硬锚点纠偏必须让路给它们。
#
# 🔴 2026-11-13 深夜：第一版漏了这道闸，立刻把已经修好的
#    「这个价有点离谱了吧」（refuse_switch，留出集 C 的条目）纠成了 ask_current
#    —— 因为句子里有"价"这个硬锚点。而"离谱"是明确否定，全句是在拒绝。
#    判据：**否定结论优先于硬锚点**。有结论词就不是在问。
_STRONG_NEG = re.compile(
    r"离谱|太贵|买不起|受不了|劝退|算了|不要了|不行了|太差|太烂|"
    r"垃圾|坑人|pass|放弃|不看了|不想买|没兴趣")


# 疑问式否定：「这台不合适吗」「这个行不行」「适合不适合我」
#
# 🔴 这是本项目反复踩的坑，规则里已经修过一轮（见 _negates_current 的注释），
#    协作层必须继承 —— 模型在这方面是**系统性犯错**的：
#      「这个行不行」   → 模型判 refuse_switch（看到"不行"）
#      「这台不合适吗」 → 模型判 refuse_switch（看到"不合适"）
#    但这些都是**在问**，不是在下结论。
#    判错的后果：用户只是问问，系统当他不想要了，直接换台 —— 那一台就白推荐了。
_NEG_WORD = re.compile(r"不(行|合适|适合|好|对|太|够)|算了|不要|换掉|pass|没(有)?")
_QUESTION_TAIL = re.compile(
    r"(吗|么|呢|不)\s*[？?]?\s*$|"
    r"(行不行|好不好|对不对|合适不合适|适合不适合|够不够|值不值|"
    r"能不能|会不会|是不是|有没有|要不要)")


def _is_question_negation(t):
    """这句是"疑问式否定"吗 —— 即带否定词，但整体是在问。

    判据（三条都要满足）：
      ① 含否定词（不行/不合适/不要…）
      ② 呈疑问形态（结尾"吗/呢/？"，或含"行不行/合不合适"这类反复问）
      ③ **不是在做"描述一种机器"的名词化**（以「的」结尾）

    🔴 ③ 是 2026-11-13 补的，实测抓到：
       「有没有带独显的」—— ①"没有"命中，②"有没有"命中，
       于是判成 ask_current（在问当前这台有没有独显）。
       但这句意思是"给我一台带独显的"，是**提新需求**，不是追问。
       判错的后果：用户要独显机，系统只在讲当前这台没独显。
       判据：中文里「…的」结尾是在说"那种东西"，不是问句。
    """
    if t.rstrip("。！!～~ ").endswith("的"):
        return False
    # 🔴 「没别的选择了吗」「没别家了吗」—— 带"没…吗"但意思是**催着要别的**，
    #    不是问当前这台。2026-11-13 留出集 BATCH_B 抓到的：
    #    这句原来命中 ①"没有" ②"吗" → 判 ask_current，
    #    但用户明明是在说"你手上就这么点？"。
    #    判据：出现"别的/其他/别家/选择"这类**指向其他候选**的词，就不算追问当前。
    if re.search(r"别的|其他|别家|选择|候选", t):
        return False

    # 🔴 2026-11-30：**整句在提需求时，疑问式否定让位**。
    #
    #    163 条保持集实测被抓到的：
    #      「萌新想要配置3w左右的电脑(包括显示器),打游戏性能要好,
    #        帧数啥的尽量高一些,rgb可以不要,求推荐」
    #      gold=state_new_need  模型=state_new_need  → 被这条判成 ask_current
    #
    #    「rgb可以不要」里的"不要"命中了否定词，但整句是在
    #    **提需求**（3w / 打游戏 / 帧数高 / 求推荐）。
    #
    #    判据：有强需求信号 → 不是疑问式否定。
    _STRONG_NEED_SIGNAL = re.search(
        r"求推荐|推荐一下|想要|想配|想买|帮我配|帮我选|"
        r"\d+\s*[wW万元]|\d{3,5}\s*元|预算|"
        r"打游戏|剪视频|写代码|跑模型|做设计|办公|学习|"
        r"性能要好|性能够|帧数|配置", t)
    if _STRONG_NEED_SIGNAL:
        return False

    if not _NEG_WORD.search(t):
        return False
    if _QUESTION_TAIL.search(t):
        return True
    if t.endswith(("？", "?")) and not re.search(r"[了吧啊呀]\s*[？?]?$", t):
        return True
    return False


# 确认式：「就是这台」「指的就是它」「我说的就是刚推荐那台」
#
# 🔴 2026-11-13 test_intent [1] 抓到 3 条，模型全判错：
#      「就是这台」     → refuse_switch（看到"就是"里的"是"？）
#      「指的就是它」   → state_new_need
#      「我说的就是刚刚你给我推荐的那一台啊」 → state_new_need
#    这几句是**在确认**"我说的就是当前这台"，必须判 ask_current。
#    判错的后果：用户说"就是这台"（意思是你说的对），系统却当成"要换台"。
#    这一类是封闭句式，规则能确定地认。
_CONFIRM_CURRENT = re.compile(
    r"(就是|正是|指的?是|说的?是|问的?是|要的?是)\s*"
    r"(?:你\s*)?(?:刚才|刚刚)?\s*(?:给我)?\s*(?:推荐|说|提|讲)?\s*"
    r"(?:的)?\s*(?:那|这)\s*(?:一)?\s*(?:台|款|个|部|机器|机型|型号)"
    r"|^(就是|正是)(这|那)\s*(台|款|个|部)?\s*$"
    r"|指的就是(它|这|那)"
    # 「我说的就是刚刚你给我推荐的那一台」——"我说的"这个前置成分让上面
    # 第一条匹配不到（它要求"就是"紧跟在句首或"是"后面）。
    # 这里补一条：只要是「…说的就是（你）…推荐…那台」，都算确认。
    r"|(我说的?|我说的|问的?|指的是).{0,12}(就是|正是).{0,12}"
    r"(那|这)\s*(一)?\s*(台|款|个|部)")


def classify(text, focus=None, allow_model=True):
    """意图层入口。返回 (intent, why)。
    """
    t = (text or "").strip()

    # 1. 无实义 —— 不必问模型（省 0.2 秒，且结论必然相同）
    han = [c for c in t if "\u4e00" <= c <= "\u9fa5"]
    # 🔴🔴 2026-11-26 修：**有数字就不算无实义**。
    #
    #    事故：「5000到6000」「3000-5000」被判 unknown。
    #    因为 "到" 一个汉字、"5000""6000" 是数字（不算 han）→ len(han)=1 < 2。
    #
    #    但纯数字区间是**有效的价位表达**，该判 state_range。
    #    修法：只要句子里有 3 位以上数字（价位），就不是无实义。
    _has_num = bool(re.search(r"\d{3,}|[一二三四五六七八九]千|[一二三四五六七八九]万", t))
    if not t or (len(han) < 2 and not _has_num):
        return agent.INTENT_UNKNOWN, "rule:无实义"

    # 2. 🔴 2026-11-18：**限电/供电约束** —— 必须在模型之前拦。
    #
    #    为什么加（用户实测复现）：
    #      「宿舍限电400瓦」模型判成 ask_current / topic=battery / fit=True
    #      正确应该是 state_new_need（在补充一个环境约束，不是问电池）
    #
    #    这条在 2026-11-17 修过一次，但那次修的是 **corrections 训练集**
    #    （加了样本），模型没重训 → 行为没变 → 今天又复现。
    #    教训：**光有训练样本不够，高频且判据明确的句子要有规则兜底。**
    #
    #    判据为什么可靠（这次不是猜的）：
    #      「限电/供电 + 数字 + 瓦」这个组合，语义只有一种 ——
    #      用户在校验环境约束。它不可能是"问电池"：
    #      问电池会说"电池多大/能撑多久"，不会说"限电 400 瓦"。
    #    反例排除：带问号的"限电 500W 能用吗"——那句也算补充条件
    #      （用户拿条件问可行性，仍要记槽位），所以问号不影响判定。
    if re.search(r"(限电|供电|插座|跳闸|功率限制|限功率)", t) and \
            re.search(r"\d+\s*[Ww瓦千]|[一二三四五六七八九十百]+\s*瓦", t):
        return agent.INTENT_STATE_NEW_NEED, "rule:限电/供电约束（补充条件）"
    if re.search(r"(限电|供电|插座|跳闸)", t) and \
            re.search(r"(宿舍|寝室|家里|学校|租房)", t):
        return agent.INTENT_STATE_NEW_NEED, "rule:限电场景（补充条件）"
    if not allow_model:
        # 没有模型时的纯规则退化路径（离线/模型挂了时用）
        return agent._classify_intent_rule(t, focus), "rule:仅规则（模型禁用）"

    # 2. list_others 的**明确**句式 —— 这一类规则可靠
    #
    # 🔴 但"还有别的吗"不算明确。实测 2026-11-13：
    #    这句在 test_intent 里被标成 refuse_switch（换台），
    #    而 LIST_OTHERS_PAT 里含"还有.{0,8}别的" → 规则判成 list_others，测挂了。
    #    这两类的实际区别是：用户是"想换掉这台"还是"想看看剩下还有哪些"，
    #    靠字面分不开（"还有别的吗"两种解读都通）。
    #    所以只把**明确说"列出来/都看看"**的交给规则，其余问模型。
    if re.search(r"(列|摆)(出|一)?(来|一下)|都(给)?我?(列|看|说)|"
                 r"剩下的|其余的|剩下的|一次说完|全部列出|"
                 # 🔴🔴 2026-11-26 删除：原来这里还有一条
                 #    (还有|再有|再给|能看|想看).{0,4}(别的|其他|几个)
                 #    → list_others，把「还有别的吗」「能看看别的吗」
                 #    「再看看别的吧」「算了看别的」全判成了要清单。
                 #
                 #    这些其实都是**换一台**。老模型 v5 会把它们判 refuse_switch，
                 #    而当时交互只推 1 台，所以打了补丁改成列清单。
                 #    但 v7 判 refuse_switch 是对的，产品行为也是「换一台推」。
                 #
                 #    真要清单会说「全部列出」「都列出来」「剩余的都给我」——
                 #    上面的「列|摆出来」「都给我列」「剩下的|其余的」已覆盖。
                 r"多.{0,2}(几个|几台)", t):
        return agent.INTENT_LIST_OTHERS, "rule:要更多候选"

    # 2b. 🔴 2026-11-27：**「价位 + 配/装/主机」= state_new_need**。
    #
    #     事故（v9 评测 16 条错判）：
    #       「五千配电脑」           → 模型判 state_range ✗
    #       「五千预算配电脑主机」     → state_range ✗
    #       「一万左右的电脑配置清单」  → state_range ✗
    #       「预算7q到8000配一台打游戏的电脑」→ state_range ✗
    #
    #     训练集同类 37 条都标 state_new_need，模型也学到了 ——
    #     但只对「配个 / 配台 / 配一台」这种带量词的形态有效，
    #     换成「配电脑 / 配置清单」这种紧凑说法就退回 state_range。
    #     这不是标签错，是措辞泛化不足。
    #
    #     判据：「价位 + 要成品」的组合语义只有一种 —— 用户在要求配一套。
    #       必须同时有：
    #         价位（3 位以上数字 / 中文钱数）
    #         且 要成品词（配|装|组|主机|整机|配置单|清单|推荐配置）
    #       反例排除：「5000以内有哪些」没有"配"→ 不触发；
    #                「五千到七千」纯价位 → 不触发。
    _HAS_PRICE = re.search(
        r"\d{3,}|[一二三四五六七八九十]+千|[一二三四五六七八九十]+万|"
        r"\d+\s*千|\d+\s*万|\d+\s*[kKqQ]", t)

    # 🔴 2026-11-27 补：**「看看/点评/修改/优化 + 配置」= ask_current**。
    #
    #    「求大佬看看配置」「求修改配置单」「萌新求大佬们看看配置?」
    #    模型判 state_new_need（"配置"这个词让它以为在提需求），实际是
    #    在让系统审视一份**已有的**配置单 —— 那是 ask_current。
    #
    #    为什么必须在规则里拦：这类句子是论坛最常见的求点评句式，
    #    模型对「配置」一词的注意力压过了「看看/点评」这个动作。
    #    判据：动词（看看|点评|修改|优化|审一下）+ 配置（单）→ ask_current。
    _REVIEW_CFG = re.search(
        r"(看看|看一下|帮忙看|点评|评价|修改|优化|改改|审|检查)"
        r"[^。！？]{0,6}(配置|方案|单子)", t) or \
        re.search(r"(配置|方案|单子)[^。！？]{0,6}(有没有问题|怎么改|合理吗|行不行)", t)
    if _REVIEW_CFG:
        return agent.INTENT_ASK_CURRENT, "rule:求点评已有配置"

    # 「价位 + 要成品」：配/装/组 + 电脑/主机/配置单
    _WANT_BUILD = re.search(
        r"(配|装|组)[^。！？，,]{0,6}(电脑|主机|整机|机子|配置)|"
        r"配置单|配置清单|推荐配置|电脑配置|主机配置|装机|"
        # 🔴 2026-11-28 补：可能补语形态。「预算8000有几台能配」
        #    「8000配得下几台」—— 这里"配"后面跟的是能/得/下，
        #    不是具体型号词，但语义就是"这个预算能配出什么"。
        r"(配|装)[得能下起出]|能(配|装)|配得出|装得下", t)
    if _HAS_PRICE and _WANT_BUILD:
        return agent.INTENT_STATE_NEW_NEED, "rule:价位+要成品（配/装/主机）"

    # 🔴 2026-11-27 补：**「价位 + 品类 + 推荐」也 = state_new_need**。
    #
    #    「笔记本电脑推荐!预算8千以内?」  → state_range ✗
    #    「求推荐笔记本,预算7k~8k」      → state_range ✗
    #    「5000元左右的笔记本电脑哪个性价比高推荐几款」→ state_range ✗
    #
    #    这类没有「配/装」动作词，但有「品类 + 推荐/哪个好」，
    #    语义是"要我按这个价位在笔记本里挑"—— 这就是提需求。
    #
    #    判据：价位 + 品类词 + (推荐|哪个|哪款|性价比|有哪些|求)
    _CAT_WORD = re.search(
        r"(笔记本|游戏本|轻薄本|本子|台式机?|主机|整机|电脑)", t)
    _ASK_RECO = re.search(
        r"(推荐|求推荐|哪个|哪款|哪些|性价比|有什么好|求介绍|给个建议|"
        r"想买|要买|想入|准备买|打算买|想要|需要一个|要一个)", t)
    if _HAS_PRICE and _CAT_WORD and _ASK_RECO:
        return agent.INTENT_STATE_NEW_NEED, "rule:价位+品类+求推荐"

    # 2c. 🔴 2026-11-27：**「要清单 vs 换一台」的歧义统一**。
    #
    #   v9 评测里 7 条错判全在这两类之间摇摆，而且同一句话因 focus 不同
    #   判出不同结果（「别的牌子有吗」无focus→refuse_switch，有focus→list_others）。
    #
    #   根因：这两个意图**字面高度重叠**（"还有别的吗"两种解读都通），
    #   代码注释 2026-11-26 就记过这件事（当时删掉了一条规则）。
    #   模型在这种情况下必然摇摆 —— 不是数据不够，是语义本身有歧义。
    #
    #   解法：**按"用户想要 1 台还是 N 台"统一**，这个判据语言学上分得开：
    #
    #     复数词（几个/几台/哪些/还有什么）→ 用户明确要"多台"→ list_others
    #     抱怨太少（就一台啊/就这些/这么少）→ 要更多 → list_others
    #     换台语气（别的吧/换一个/不要这个）→ 换 1 台 → refuse_switch
    #
    #   为什么按这个分而不是按"像哪类"：
    #     换一台 = 推下一台（1 台）；要清单 = 列全部（N 台）。
    #     用户说「再推荐几个」只推一台他还会再问；
    #     说「别的吧」给他列一堆反而觉得没听懂。
    # 🔴 2026-11-27 二次修：**「几台」有歧义，必须看问法**。
    #
    #    「五千以下有几台」「游戏本一共几台」→ 统计量查询 → analyze
    #    「再给我几个」「还有几个能选」     → 要更多候选 → list_others
    #
    #    分界线：是问"库里有多少"（有/一共/多少 + 几台）还是
    #           "再给我几个"（再/还 + 动词）。
    #    原来写成裸的「(几|多)(个|台|款)」→ 把统计类也吃进 list_others，
    #    导致 analyze 从 82.4% 掉到 76.5%。
    # 只有「有/一共/总共/多少/统计」+ 数量词才算统计问法。
    # 裸的「几个/几台」不算 —— 「还有几个能选」是要更多候选，不是统计。
    _COUNT_ASK = re.search(
        r"(有|一共|总共|多少|统计)[^。！？]{0,6}"
        r"(几台|几个|多少台|多少个|台数|数量)", t)
    _WANT_MANY = re.search(
        r"(再|还|多)(给|推|来|列|说|介绍)|"
        r"(再|还|多)[^。！？]{0,4}(几|些|点)|"
        r"哪些|还有什么|都有什么|都有哪些|"
        r"就(一|1)(台|个|款)|就(这|那)(些|几)|这么少|太少了|还有(吗|么)",
        t)
    _WANT_SWITCH = re.search(
        r"^(别的|其他的?|换的?)吧|换个|换一[台个]|换掉|"
        r"不要(这个|这台|了)|不喜欢|算了|下一个|换别的", t)
    # 问"要不要换某配件"是在问当前这台 —— 优先于上面两条
    _ASK_REPLACE_PART = re.search(
        r"(还用换|需要换|要不要换|用换吗|换个(主板|内存|硬盘|电源))", t)

    if _ASK_REPLACE_PART:
        return agent.INTENT_ASK_CURRENT, "rule:问配件要不要换（指当前这台）"
    # 统计问法优先：问"有多少台"是统计全库，不是要清单。
    #
    # 🔴 2026-11-28 修：**两种否决**。
    #    ① 「还有几个能选」—— "还/再"是索取语气，不是统计
    #    ② 「预算8000有几台能配」—— "能配"是装机意图，
    #       "有几台"在这里是"能配几套"，不是问库容量。
    #       交叉测试发现的：_COUNT_ASK 抢走了装机意图。
    #       判据：句中有「配/装/组」动作词 → 是装机，不是统计。
    _MORE_HINT = re.search(r"(还|再|多)[^。！？]{0,3}(几|些)", t)
    _BUILD_HINT = re.search(r"(配|装|组)", t)
    if _COUNT_ASK and not _MORE_HINT and not _BUILD_HINT:
        return agent.INTENT_ANALYZE, "rule:问数量（统计全库）"
    # 🔴 2026-11-30：**有需求描述时，「有哪些」不是复数词**。
    #
    #    163 条保持集实测被抓到的：
    #      「适合大学生的游戏本有哪些推荐?」
    #      gold=state_new_need  模型=state_new_need  线上=list_others
    #
    #    用户是在**提需求**（人群+品类+要推荐），不是"再给我几台看看"。
    #    `_WANT_MANY` 的 `哪些|都有哪些` 命中就判成 list_others，太粗。
    #
    #    判据：句中有需求描述（人群/专业/用途/预算/场景/属性词）→ 不判复数词。
    _NEED_DESC = re.search(
        r"(适合|推荐|配置|要求|需求|用来|主要|预算|价位|\d{3,5}\s*元|"
        r"学生|大学生|研究生|专业|宿舍|办公|设计|剪辑|编程|游戏|"
        r"轻薄|便携|耐用|几年)", t)
    if _WANT_MANY and not _NEED_DESC:
        return agent.INTENT_LIST_OTHERS, "rule:复数词（要多台）"
    if _WANT_SWITCH:
        return agent.INTENT_REFUSE_SWITCH, "rule:换台语气"

    # 3. 无 focus 时不许出现 ask_current —— 这是硬约束，先拦在模型前面。
    #
    # 🔴 为什么必须在模型之前拦（2026-11-13 test_intent [5] 抓到的）：
    #    没有"当前这台"这个前提时，"这台怎么样""保修几年"**没有指代对象**。
    #    模型不知道这个语境，一律判 ask_current —— 3 条全错。
    #    规则的注释里本来就写了这条（"没有焦点时不能确认"），
    #    协作层必须继承，不能因为换了实现就丢掉。
    #    处理方式：判成 state_new_need（提需求），让系统去反问缺的条件。
    if not focus:
        m_lab, m_why = model_intent(t, focus)
        if m_lab == agent.INTENT_ASK_CURRENT:
            return agent.INTENT_STATE_NEW_NEED, m_why + "（无 focus，不许指向当前）"
        return m_lab, m_why

    # 4. 确认式「就是这台」—— 有 focus 时必须判 ask_current
    if focus and _CONFIRM_CURRENT.search(t):
        return agent.INTENT_ASK_CURRENT, "rule:确认式（就是当前这台）"

    # 4b. 跨型号对比：「这个型号和那个型号哪个好」
    #
    # 🔴 2026-11-13 test_intent [2] 抓到：模型判成 ask_current。
    #    原因可以理解 —— 句子里有"这个"，看着像在说当前这台。
    #    但它在比较**两个型号**，不是问当前这台怎么样。
    #    判错的后果：用户想横向比两台，系统只讲了当前这台，问题没答。
    #    规则的 REF_NOT_CURRENT 本来就能认这句（实测 True），
    #    所以这一类直接交给规则，不走模型。
    if re.search(r"(这个|那个|这|那)\s*(型号|款|台|机)", t) and \
            re.search(r"和|跟|与|比", t) and re.search(r"哪个|哪个好|哪个更|对比|比较", t):
        return agent.INTENT_STATE_RANGE, "rule:跨型号对比"

    # 5. 疑问 vs 否定：不许把反问读成否定
    #
    # 🔴 2026-11-13 test_intent [3] 抓到 3 条：
    #    「这个行不行」「这台不合适吗」「这台适合不适合我」
    #    模型看到"不行""不合适"就判 refuse_switch —— 但那是**在问**，
    #    不是在下结论。判错的后果：用户只是问问，系统当他不想要了，直接换台。
    #    规则里本来就有一条专门处理这个（_negates_current），协作层要继承。
    if _is_question_negation(t):
        return agent.INTENT_ASK_CURRENT, "rule:疑问式否定（是在问，不是在拒绝）"

    # 4c. 「条件从句 + 指着这台问」—— 条件从句是在**假设**，主语还是这台。
    #
    # 🔴 2026-11-13 晚（留出集 C 最后一条）：
    #    「要是能分期的话这台合适吗」→ 模型判 state_range（看到了"要是…的话"）
    #    「如果预算够这台怎么样」    → 同样判 state_range
    #    两句都在**问当前这台行不行**，"要是能分期/如果预算够"只是附加的假设，
    #    不是"给我一台某个价位段的机器"。判错的后果：用户问这台行不行，
    #    系统重新推了一台 —— 问题没答，还顺手换了他没要求换的机器。
    #
    #    判据（两条都要满足，缺一不可）：
    #      ① 句子里有**明确的指示代词指向当前这台**：这台/这个/这款/它
    #      ② 有匹配度疑问：合适吗/怎么样/行不行/够用吗…
    #    为什么敢压模型：这是"主语 + 谓语"都写明的句子，不是省略句，
    #    规则读得比模型稳。模型吃亏在它对"要是/如果"这个信号过敏。
    #
    #    ⚠️ 不能放宽成"只要有'这台'就判 ask_current" ——
    #       「这台有点贵，换个便宜点的」也有"这台"，但那是要换台。
    #       所以②必须带着，且"换/换台"类动词要排除掉。
    #
    #    🔴 2026-11-13 深夜回归（test_intent 抓到我自己的新 bug）：
    #       第一版没排除否定词，于是
    #         「这台不合适」  → ask_current（错，这是**下了结论**说不要）
    #         「这台不适合我」→ ask_current（错，同上）
    #       而「这台不合适吗」（带"吗"）确实是在问，那个由 _is_question_negation
    #       在前面处理掉了。
    #       判据：**没带疑问形态的否定 = 结论 = 不要了**。
    #       所以这里要求"若无疑问标记，则不许带否定词"。
    if (re.search(r"(这台|这个|这款|这机器|它)", t)
            and re.search(r"(合适|适合|行不行|怎么样|怎么样啊|够用|够不够|"
                          r"值不值|能不能用|撑不撑)", t)
            and not re.search(r"换|别的|其他|不要", t)
            # 无疑问形态时，否定词一律按"下结论"处理，不许拉成 ask_current
            and not (re.search(r"不合?适|不好|不行|不够|不值|不能", t)
                     and not _QUESTION_TAIL.search(t))):
        return agent.INTENT_ASK_CURRENT, "rule:指着这台问（条件从句不改变主语）"

    # 4d. 「把决定权丢回给系统」= 什么都没说清，不是"不要了"。
    #
    # 🔴 2026-11-13 留出集 D 抓到 3 条，模型全判 refuse_switch：
    #      「你看着办吧」  → refuse_switch
    #      「随便吧」      → refuse_switch
    #      「你觉得呢」    → unknown（这条对了）
    #    这正是本文件开头写的那个系统性偏向：**模型把任何"不给信息"读成"不满意"**。
    #    但"你看着办"是**授权**，不是否定 —— 用户把选择权交出来了，不是把机器否掉了。
    #    判错的后果：用户说"你看着办吧"，系统当他不要这台，默默换了一台，
    #    而他压根没说不要。
    #
    #    判据：这是封闭的客套句式，规则能确定地认，且必须**排在模型之前**。
    #    ⚠️ 不能收"随便看看"（那是 browse，要引导）、也不能收"随便推荐一个"
    #       （那是明确要推荐，走 state_new_need）—— 所以用 fullmatch，
    #       要求整句**只有**这些词，多一个字都不算。
    #       （实测：`re.fullmatch` 是这里唯一守得住的写法，
    #         用 search 会连"随便推荐一个"一起吃掉。）
    if re.fullmatch(r"\s*(你看着办|你看着办吧|看着办|随你|随便|都行|都听你的|"
                    r"你说呢|听你的|你定|你决定)\s*[吧啊呀。！？?!]*\s*", t):
        return agent.INTENT_UNKNOWN, "rule:把决定权交回来（没有新信息）"

    # 4d2. 「随便看看 / 没概念」—— 用户还没想法，但**这是要引导**，不是不要了。
    #
    # 🔴 同一批留出集 D 抓到：模型把「随便看看」判成 refuse_switch。
    #    而 agent.SOCIAL_PATTERNS 里本来就有 browse 这一类，处理方式是
    #    "先按两条路子各说一句，你更像哪边" —— 那才是对的回应。
    #    但 social 层在 run() 里排在意图层之前，判成 refuse_switch 会让它
    #    在 classify_social 之后才被看到，于是这里返回 state_new_need
    #    让主流程去问他预算用途（也是他能接住的动作）。
    #
    #    为什么不返回 unknown：unknown 会触发"我不敢瞎猜，你想做哪件"，
    #    对一个说"随便看看"的人有点冲；提需求更自然。
    # 🔴🔴 2026-11-26 改：**改成 unknown，不是 state_new_need**。
    #
    #    这条是给老模型打补丁：那时 v5 把「随便看看」判成 refuse_switch
    #    （"随便"被读成"不在意这台"）→ 规则纠成 state_new_need（要引导）。
    #
    #    但 v7 判 **unknown** 才是对的：用户什么条件都没给，
    #    `state_new_need`（加条件）这个标签名就不符 —— 他没有加任何条件。
    #    正确的产品行为是"引导式反问"（走 unknown 分支的 social 处理），
    #    不是"当成新需求去筛机器"。
    if re.search(r"随便看看|就看看|看看而已|没想法|没概念|不懂电脑", t):
        return agent.INTENT_UNKNOWN, "rule:还没想法（要引导，标签是 unknown）」"

    # 4d3. 「随便 + 推荐/挑/选」—— 语气是"随便"，动作是**明确要一台**。
    #
    # 🔴 留出集 D 同一批：「随便推荐一个」被模型判 refuse_switch。
    #    模型看到的"随便"是"不在意"，于是推成"连这台都不在意" = 不要了。
    #    但"随便推荐一个"是**委托**：你给我挑，我不挑。
    #    判错后果：用户请你随便挑一台，系统把当前这台否掉换了一台 ——
    #    结果是"换了"而不是"给一台"，用户会觉得它没听懂"随便"。
    #    判据：有推荐/挑选类动词就按"提需求"办，不管语气多随意。
    # 🔴 2026-11-26 修：加两个排除。
    #    「再来一台」被这条误吃成"委托挑选"（因为正则里 `来` + `一台` 匹配），
    #    但它是**换台**：用户已经看到一台了，说"再来一台"= 换。
    #    对比「来一台」才是委托（还没看过任何东西）。
    #    另外排除「还有」，同理。
    # ⚠️ 2026-11-30：**「几个」不在这条规则里**。
    #    实测「再推荐几个」被判成"委托挑一台"→ state_new_need，
    #    但「几个」明显是多个 → list_others。
    #    单数量词（一/个/台）才是"挑一个"的意思。
    if re.search(r"(随便|随意|你|帮我|给我)?\s*(推荐|挑|选|来|整)(一|个|台)", t) \
            and not re.search(r"换|不要|别的|其他|再来|还有|再给|下一个", t):
        return agent.INTENT_STATE_NEW_NEED, "rule:委托挑选（要一台，不是不要）」"

    # 4e. 「就这些？」「就这？」—— 嫌候选少，要更多。
    #
    # 🔴 2026-11-13 留出集 D：模型判 refuse_switch（"就"字被读成限制/否定）。
    #    但用户的意思是"你手上就这么点？"，要的是**把剩下的都拿出来**。
    #    判成 refuse_switch 只会换掉一台，用户还得再问一次 —— 和 list_others 的
    #    区别就在"要一台新的"还是"要看全剩下的"。
    #    这类句式极短且封闭，规则能认。
    if re.fullmatch(r"\s*就\s*(这|这些|这么点|这几个|这几台)\s*[？?。]?\s*"
                    r"|^\s*就\s*这\s*[？?]?\s*$", t) or \
            re.search(r"就(这|这么)点|就(这|这些)(几台|几个)?[？?]", t):
        return agent.INTENT_LIST_OTHERS, "rule:嫌候选少（要更多）"

    # 4f. 「还有没有别家」「有没有别的牌子」—— 要**其他品牌**的候选。

    # 4f2. 「还有更便宜的吗」—— 要一台**更满足条件**的，是换台，不是列清单。
    #
    # 🔴 2026-11-16（毕设反转后 followup 评测抓到）：模型判 list_others ——
    #    它看到"还有"就往"要更多候选"上想。但"更便宜/更轻/更强"是在**改条件**
    #    （把预算压得更低），预期动作是按新条件换一台，不是把现有的全列出来。
    #    判错的体验：用户要更便宜的，系统甩出一串清单让他自己找。
    #    判据：还有 + 更X的（封闭的比较级集合），必须排在模型之后做否决。
    if re.search(r"还有?更?(便宜|轻|薄|贵|好|强|高配|低配|划算)", t) \
            and re.search(r"的吗|么|吗\s*[？?]?\s*$|有没有|有没", t):
        return agent.INTENT_REFUSE_SWITCH, "rule:还有更X的（要换一台，不是列清单）"

    #
    # 🔴 2026-11-13 深夜（留出集 E 首跑抓到，2 条里的 1 条）：
    #    「还有没有别家」模型判 refuse_switch —— 又是那个偏向。
    #    但用户没否掉当前这台，他在问"你手上还有几个牌子"。
    #    预期行为是把剩下的（不同品牌的）列出来。
    #    判据：带"别家/别的牌子/其他品牌"+"有没有/还有" → 要清单。
    #    ⚠️ 这和 BRAND_SWITCH（"换品牌"）不同：那是要换掉，
    #       这是想看全 —— 两个动作不一样，别混。
    if re.search(r"(别家|别的牌子|别的品牌|其他牌子|其他品牌)", t) and \
            re.search(r"有没有|还有|有吗|有没", t):
        return agent.INTENT_LIST_OTHERS, "rule:要其他品牌的候选"

    # 4g. 「我考虑一下」「再看看」—— 用户要时间，不是不要了。
    #
    # 🔴 同一批留出集 E 抓到，模型判 refuse_switch。
    #    这句和「算了不看了」的区别很关键：
    #      「算了不看了」  = 关掉这一次对话 → 换台没意义，但也不是拒绝这台
    #      「我考虑一下」  = **保留**这台，他要想想 → 系统该留住这台，别动
    #    判错后果：用户说"我再想想"，系统立刻换了一台新的 —— 他会觉得被催着走。
    #    处理：判 unknown（没有新信息），由反问闸承接，focus 保持不变。
    if re.search(r"考虑一下|考虑考虑|再想想|想一想|我琢磨|琢磨一下|"
                 r"容我想想|先想想|回去想想", t):
        return agent.INTENT_UNKNOWN, "rule:要时间考虑（保留当前这台，别动）"

    # 5. 其余交给模型
    m_lab, m_why = model_intent(t, focus)

    # 5b. 🔴 模型说"要新的/不要这台"，但句子里有**硬锚点**且没有给新条件
    #     → 这是在问当前这台，模型读偏了（见 _HARD_ANCHOR 处的注释）。
    #
    #     实测抓到：「能跑 PS 吗」→ 模型 state_new_need。
    #     这句没有"我想/给我/换"这类动词，硬锚点"能跑"也在，
    #     主语只能是当前这台 —— 模型把"能不能干某事"读成了"要一台能干的"。
    #
    #     ⚠️ 只在模型判 state_new_need / refuse_switch 时纠，不动其他标签：
    #       · 判 ask_current 已经对了，不用管
    #       · 判 list_others / state_range 有各自的明确句式，上面已经拦过
    if m_lab in (agent.INTENT_STATE_NEW_NEED, agent.INTENT_REFUSE_SWITCH):
        has_anchor = any(w in t for w in _HARD_ANCHOR)
        gives_new_cond = bool(_NEW_COND_VERB.search(t))
        strong_neg = bool(_STRONG_NEG.search(t))
        # 🔴 形态闸（2026-11-13 深夜，"这台不合适"那次回归的教训）：
        #    **无疑问形态的否定陈述 = 下了结论 = 不要了**，不许纠成"在问"。
        #    「这台不合适」（陈述） vs 「这台不合适吗」（疑问）——
        #    差别就在这一道闸上。_is_question_negation 前面已处理该问的那支，
        #    走到这里的否定陈述就是真的否定。
        neg_statement = bool(re.search(r"不合?适|不好|不行|不够|不值|不能|太差|太烂", t)) \
            and not _QUESTION_TAIL.search(t)
        if has_anchor and not gives_new_cond and not strong_neg and not neg_statement:
            return (agent.INTENT_ASK_CURRENT,
                    "rule:有硬锚点且无新条件动词（模型判 %s，纠回问当前这台）" % m_lab)

    # 5c. 🔴 模型说"在说某个范围/价位"，但**规则判的是 ask_current**，且句子里
    #     有指向当前这台的主语 + 匹配度疑问 → 这是在问"这台配不配这个数"。
    #
    #     2026-11-13 深夜（test_attack7 从 80/80 掉到 79/80 时才抓到，是**我这轮引入的**）：
    #        「这机器预算够吗5000」
    #        规则：ask_current（对）—— 有"这机器"+“够吗”，主语和疑问都明确
    #        模型：state_range（错）—— 它只看到一个裸数字 5000，就当成"在说价位段"
    #        接线后模型优先，于是 budget 被改成 5000、机器从 MateBook 14 换成战66。
    #        用户问的是"这台配不配 5000"，得到的是"换了台 5000 的"。
    #
    #     判据（两条同时满足，否则不纠）：
    #       ① 规则明确判 ask_current（不是 unknown —— 那是没信息，不是对）
    #       ② 有指向当前这台的主语：这机器/这台/这个/它
    #       ③ 有匹配度疑问：够吗/够不够/行吗/能行吗…
    #     不满足就照模型办 —— 「这个价位有什么」（纯范围）不会被这条抓住，
    #     因为它没有①（规则判的就是 range）也没有③。
    if m_lab == agent.INTENT_STATE_RANGE:
        rule_lab = agent._classify_intent_rule(t, focus)
        if (rule_lab == agent.INTENT_ASK_CURRENT
                and re.search(r"(这|那)(机器|台|个|款|机型)|它", t)
                and re.search(r"够吗|够不够|够用|行吗|行不行|能不能|撑得住|"
                              r"值不值|合适|适合", t)):
            return (agent.INTENT_ASK_CURRENT,
                    "rule:主语是当前这台且问匹配度（模型判 state_range，纠回问当前这台）")

    # 6. 🔴 2026-11-30：**模型判 unknown 时，规则不许覆盖。**
    #
    #    原逻辑：「模型判不出，但规则有个非 unknown 的答案 → 给规则一个机会」。
    #    163 条保持集实测，这条改坏了 4 条：
    #
    #      「不太懂这个」  gold=unknown 模型=unknown → 线上 ask_current ✗
    #      「嗯嗯 那个」   gold=unknown 模型=unknown → 线上 ask_current ✗
    #      「行吧」       gold=unknown 模型=unknown → 线上 refuse_switch ✗
    #      「先这样吧」    gold=unknown 模型=unknown → 线上 refuse_switch ✗
    #
    #    **模型说 unknown 往往是对的** —— 用户确实没说明白，
    #    或者只是语气词。这时规则硬猜（追问/换台）反而错。
    #
    #    这和项目原则一致：模型为主，规则兜底。
    #    兜底是「模型错了才出手」，不是「模型不确定就抢答」。

    # 7. 🔴 2026-11-21：**analyze 意图的否决层**。
    #
    #    加 analyze 后模型把这类句子误判了（用 git 旧版对照实测）：
    #      「这个价在市场上算什么水平」旧=ask_current → 新=state_range
    #        （不是 analyze，但也被带偏了 —— SYS 加了一类，模型整体判断漂了）
    #      「我要这个机器的升级版」旧=state_new_need → 新=refuse_switch
    #        （"升级版"是**要更好的**，不是"不要这台"）
    #
    #    判据：问的是**当前这一台的价位水平**（"这个价…算什么水平"），
    #    既不是全库统计（analyze），也不是"说价位段"（state_range）——
    #    它在问这一台贵不贵。
    #
    #    ⚠️ 但**不能判成 ask_current**：这类问题在 agent 里有一条专门的
    #    `compare` 路径（用库内数据算出真实排名，见 _answer_price_position）。
    #    判成 ask_current 会走追问分支，答成"这台多重"那种参数复述，
    #    反而丢了"第几名"这个有价值的信息（test_attack6 三条用例就是测这个）。
    #
    #    所以这里**不动 intent**，只保证它不被 analyze 抢走。
    #    price 相关的问题交给 state_range 语义，由 agent 的 ask_price 分支接。
    if m_lab == agent.INTENT_ANALYZE:
        _is_price_ask = bool(
            re.search(r"(这个价|这价格|这价|这个价钱)", t)
            and re.search(r"算什么|什么水平|怎么样|划算|贵不贵|值不值|合理", t))
        if _is_price_ask:
            return (agent.INTENT_STATE_RANGE,
                    "rule:问当前这台的价位水平（走价格位置分支，不是全库统计）")

    # 「我要这个机器的升级版」「想要更高配的」—— 是**提新需求**，不是换台。
    # 判据：「升级版/更高配/更好的」指向"要更强的"，而换台是否定当前这台。
    # 实测：旧版 state_new_need（对），加 analyze 后变 refuse_switch（错）。
    if re.search(r"(升级版|升级款|更高配|更高配版|顶配版|加强版)", t) and \
            not re.search(r"(不要|不想要|换掉|算了)", t):
        return (agent.INTENT_STATE_NEW_NEED,
                "rule:要更高配的（不是不要这台）")

    if m_lab == agent.INTENT_ANALYZE:
        _has_stat = re.search(_STAT_PAT, t)
        # 判据统一在 _analyze_veto_label（原来这里和 model_route 各抄一份，
        # 改一份漏一份 —— 实测只改这里没用，「这个价格的机器有什么」仍然错）。
        _veto = _analyze_veto_label(t, _has_stat)
        if _veto:
            return _veto

    # 🔴🔴 2026-11-26：**纯用途短句兜底**。
    #
    #    事故：v7 把「写代码」「用来剪视频」「拿他打游戏」判成 ask_current，
    #    但它们明显是在说用途（加条件）。根因是 fit 字段训练污染
    #    （模型把 intent 填成了 "fit"），数据和 prompt 已修，
    #    但要重训才生效 —— 这里先用规则兜住这类高频句子。
    #
    #    判据（5 条同时满足，见 _is_pure_use）：
    #      模型判 ask_current + 句子短 + 无指代当前的主语 + 无疑问标记 + 匹配用途词
    #    ⇒ 「写代码」改判 state_new_need
    #    ⇒ 「这台能写代码吗」不动（有主语+疑问）
    if m_lab == agent.INTENT_ASK_CURRENT and _is_pure_use(t):
        return (agent.INTENT_STATE_NEW_NEED,
                "rule:纯用途短句（无主语无疑问，模型判 ask_current，改为加条件）")

    # 🔴 2026-11-26：**台式品类词兜底**。
    #    v8 把「台式机」「要台式机」「桌面机行吗」「得有台式」
    #    判成 refuse_switch（模型学到"台式→倾向换台"，因为训练数据里
    #    「换个台式的」和纯"台式"句混着）。这几句是首次提台式需求。
    #    判据：台式词 + 模型判 refuse_switch + 无换台动词。
    if m_lab == agent.INTENT_REFUSE_SWITCH and _DESKTOP_CAT.search(t) \
            and not _SWITCH_VERB.search(t):
        return (agent.INTENT_STATE_NEW_NEED,
                "rule:台式品类词且无换台动词（模型判 refuse_switch，改为加条件）")

    return m_lab, m_why

# ================================================================
# 统一路由入口（2026-11-16 · 毕设架构反转：「模型为主，规则兜底」）
# ================================================================
# 🔴 为什么要这一层（回答"你的系统里模型到底在干什么"）：
#
#    反转前：六类意图之外的三个路由面 —— 追问主题（FOLLOWUP_KW ×10）、
#    匹配度（FIT_KW ×11）、换台（SWITCH_KW）—— 全是词表。
#    `_run` 109 个 if/elif，答辩时评委一句"你的 AI 在哪"就答不上来。
#
#    反转后：**一次模型推理出全部路由决策**（intent + topic + fit），
#    词表从"先答"降为"模型不可用/没给出时兜底"。
#    调用次数不增（同一次推理、共享缓存），覆盖面扩大三倍。
#
# 🔴 规则保留的两种身份（不许取消，这是"兜底"的全部内容）：
#    ① 形态明确的**硬否决**（如「我的要求是…」= 给条件不是追问）——
#       这是真实事故（M05）修出来的，模型判错了也要拦。
#    ② **降级兜底**：模型挂了 / 超时 / 字段非法 —— 系统必须还能跑。
#    除此之外的一切路由判断都由模型给出。

# 词 → 主题 的兜底映射。来源就是 agent.FOLLOWUP_KW 和 _topic_of 里已有的分组，
# 这里按主题重新组织（词表本身不动 —— 兜底时还要用它）。
_TOPIC_KW = [
    ("service",   ["品控", "售后", "保修", "质量", "耐用", "返修", "维修", "坏", "修"]),
    ("screen",    ["屏幕", "屏"]),
    ("keyboard",  ["键盘"]),
    ("noise",     ["噪音", "风扇"]),
    ("build",     ["做工"]),
    ("weight",    ["沉不沉", "重不重", "多重", "重量"]),
    ("battery",   ["续航", "电池"]),
    ("price",     ["多少钱", "保值", "二手", "价格"]),
    ("config",    ["什么配置", "配置怎么样", "参数", "接口"]),
    ("pros_cons", ["缺点", "短板", "毛病", "坑", "不足", "优点", "好处", "值得", "怎么样"]),
]


def topic_by_rule(text):
    """词表兜底：这句话在问哪一面。认不出返回 None（不猜）。"""
    t = text or ""
    for tp, kws in _TOPIC_KW:
        if any(k in t for k in kws):
            return tp
    return None


def fit_by_rule(text):
    """词表兜底：是不是在问"这台满足我的要求吗"。"""
    t = text or ""
    if not any(k in t for k in agent.FIT_KW):
        return False
    # 🔴 「它有什么缺点」里有"怎么样"变体，会误命中 FIT_KW ——
    #    但那是问细节（topic=pros_cons），不是问匹配。exclude 见 agent 1543 行注释。
    if any(k in t for k in ("缺点", "短板", "毛病", "坑", "不足")):
        return False
    if any(w in t for w in agent.DEMAND_WORDS):
        return False
    return True


def route(text, focus=None):
    """统一路由入口。返回 dict：

        {"intent": 常量, "topic": str|None, "fit": bool|None,
         "why": str, "model_ok": bool}

    顺序（这就是"模型为主，规则兜底"的字面实现）：
      1. 模型一次推理出 intent + topic + fit
      2. intent 过 classify() 的规则否决层（模型已知偏向的矫正，缓存共享）
      3. topic / fit 模型没给出（非法/缺失）→ 词表兜底
      4. 模型整体不可用 → intent 走纯规则，topic/fit 全靠词表
    """
    t = (text or "").strip()
    m = model_route(t, focus)

    # intent：走完整 classify（否决层在其中，model_route 已把这次推理缓存）
    intent, why = classify(t, focus)

    if not m["ok"]:
        # 模型不可用：纯规则降级。intent 的兜底 classify 已经做了，
        # topic/fit 这里兜。
        return {"intent": intent, "why": why + "（模型不可用，全规则降级）",
                "topic": topic_by_rule(t), "fit": fit_by_rule(t),
                "model_ok": False}

    topic = m["topic"] if m["topic"] else topic_by_rule(t)
    fit = m["fit"] if m["fit"] is not None else fit_by_rule(t)

    # 🔴 2026-11-21：**规则否决 intent 时，topic/fit 也要跟着改**。
    #
    #    实测 bug：`classify()` 里的限电规则把 intent 判成 state_new_need（对），
    #    但 topic/fit 仍取模型值 → 得到 topic=battery / fit=True（错）。
    #    对抗测试抓到：「宿舍限电400瓦」期望 none/False，实际 battery/True。
    #
    #    为什么必须一起改：intent 是 state_new_need（在补充条件），
    #    那 topic 就该是 none（不是在问某个面）、fit 该是 False（不是在问匹配）。
    #    三个字段是一个整体，只改一个会自相矛盾。
    #
    #    判据：why 以 "rule:" 开头 = 规则否决了模型 → topic/fit 用规则值。
    if why.startswith("rule:"):
        topic = topic_by_rule(t) or None
        fit = fit_by_rule(t)
        # 🔴 限电/供电约束是**补充环境条件**，不是在问某个面、也不是问匹配。
        #    「限电500W能用吗」里的「能用吗」会误命中 FIT_KW → fit=True（错）。
        #    用户是拿条件问可行性，该记槽位后重判，不是在问这台适不适合。
        if re.search(r"(限电|供电|插座|跳闸|功率限制|限功率)", t):
            topic = None
            fit = False

    return {"intent": intent, "why": why, "topic": topic, "fit": fit,
            "model_ok": True}
