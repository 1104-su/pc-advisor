# -*- coding: utf-8 -*-
"""工具层：给模型用的查询工具。

🔴🔴 2026-12-01 架构回调（用户纠正）：

  用户原话：
    「为什么还是看词表？模型不能去理解吗」

  查证结果：
    · 模型 route-v10-q8 声明的能力是 capabilities=['tools','completion']
    · 实测给它对话历史后，它能把
        「告诉我前五台」→ search_models(keyword=联想, budget=8000, limit=5)
        「这几台有什么短板」→ search_models(keyword=联想, budget=8000)
        「第二台和第三台比一下」→ 直接答出第二台是拯救者R9000P
      **全部理解正确**，而正则词表永远补不全（前五台/这几台/头三个…）。

  所以架构改回 63f2dc9 的设计：
    模型读对话历史 → 自己决定查什么 → 调工具
    代码只做两件事：① 执行查询 ② 把结果格式化成模型能读的样子
    **不判断意图、不枚举指代词、不决定模型该说什么。**

  这正是用户一直强调的：
    「代码能够快速把**模型挑选的内容**给格式化，
      而不是准备好一个死的表格给列出来」
    「数据都打过标签了，加快查找可以用脚本辅助」

本文件只放工具（纯数据操作，不涉及任何意图判断）。
"""
import json
import re
import threading

import agent_pure as AP

# 🔴 2026-12-01：**"最近一次搜索结果"要跟着会话走，不能是全局、也不能只跟线程。**
#
#    踩过两次坑：
#      ① 模块级全局 `_LAST = {}`：两个用户同时聊会互相串。
#         实测轮2 用 show_table(n=[1..5]) 拿到的是别的搜索结果
#         （用户上一轮在说 ¥7999 的小新Pro14，这轮表格里是 ¥3399 的天逸300）。
#      ② 改成 threading.local：同一请求内没问题，但**跨请求就丢了** ——
#         服务是 ThreadingHTTPServer，每个 HTTP 请求一个新线程，
#         而「前五台」是下一轮才问的，那时线程早换了。
#
#    正解：按**用户 uid** 存。同一个人跨轮共享，不同人互不干扰。
#    uid 由 server.py 在每轮开始前调 set_session(uid) 设置。
_STATE = {}
_STATE_LOCK = threading.Lock()
_session = threading.local()


def set_session(uid):
    """每轮对话开始时由 server.py 调用，标明这一轮属于哪个用户。"""
    _session.uid = (uid or "anon")


def _uid():
    return getattr(_session, "uid", None) or "anon"


def _last_items():
    with _STATE_LOCK:
        return list((_STATE.get(_uid()) or {}).get("items") or [])


def _set_last_items(items):
    with _STATE_LOCK:
        cur = _STATE.setdefault(_uid(), {})
        cur["items"] = items


def get_last_picked():
    """本轮 show_table 挑中的机型（给 agent_pure 收集结构化 cards 用）。

    ⚠️ 同样按 uid 存，不能是模块级全局 —— 两个用户同时聊会互相串。
    """
    with _STATE_LOCK:
        return list((_STATE.get(_uid()) or {}).get("picked") or [])


def _set_last_picked(items):
    with _STATE_LOCK:
        cur = _STATE.setdefault(_uid(), {})
        cur["picked"] = list(items or [])


# ══════════════════════════════════════════════════════════════════
# 工具定义（给模型看的 schema）
# ══════════════════════════════════════════════════════════════════

TOOLS = [
    {"type": "function", "function": {
        "name": "search_models",
        "description": (
            "在机型库里搜索笔记本。可按品牌/型号关键词、预算上限、品类筛选。"
            "库里全是笔记本（thin=轻薄本 gaming=游戏本），台式机是拼装配件、不在这里。"
            "用户说「前五台」「这几台」时，用上一轮定的条件来搜（比如品牌、预算）。"
        ),
        "parameters": {"type": "object", "properties": {
            "keyword": {"type": "string",
                        "description": "品牌或型号片段：联想 / 拯救者 / 小新 / RTX5060。不限定就不传"},
            "budget": {"type": "integer",
                       "description": "预算上限（元）。用户说「8000左右」「预算八千」就传 8000。没提就不传"},
            "cat": {"type": "string", "enum": ["thin", "gaming"],
                    "description": "品类。不确定就不传"},
            "limit": {"type": "integer",
                      "description": "最多返回几台，默认 15。用户说「前五台」就传 5"},
            "with_review": {"type": "boolean",
                            "description": "true 时每台附上规格推导的优缺点（用户问优缺点/怎么样时传）"},
            "exclude": {"type": "array", "items": {"type": "string"},
                        "description": "排除项，如 ['amd'] ['intel'] ['nvidia'] 或品牌名 '联想'。"
                                       "用户说「不要amd」「不要联想」时传"},
        }}}},
    {"type": "function", "function": {
        "name": "get_model",
        "description": "取某台机型的完整参数（配置/屏幕/重量/接口/优缺点/质保/链接）。问某台细节时用。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string",
                     "description": "机型名称或片段，如「小新Pro14」「拯救者R9000P」"},
        }, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "stats",
        "description": "统计全库。例如「库里有哪些显卡」「联想有多少台」「平均价格」「32G 的有几台」。",
        "parameters": {"type": "object", "properties": {
            "field": {"type": "string",
                      "enum": ["gpu", "cpu", "brand", "cat", "price"],
                      "description": "要统计的字段"},
            "keyword": {"type": "string", "description": "额外关键词过滤，如 RTX5060"},
        }}, "required": ["field"]}},
    {"type": "function", "function": {
        "name": "show_table",
        "description": (
            "把挑好的几台渲染成表格给用户看（价格和链接程序会填）。"
            "要列清单、对比、列举时用。"
        ),
        "parameters": {"type": "object", "properties": {
            "n": {"type": "array", "items": {"type": "integer"},
                  "description": "序号列表，来自 search_models 返回的 n（如 [1,3,5]）"},
            "ids": {"type": "array", "items": {"type": "string"},
                    "description": "也可以用机型 id 或名字，二选一"},
            "with_review": {"type": "boolean",
                            "description": "true 时表格带好处/短板两列"},
        }}}},
    {"type": "function", "function": {
        "name": "list_parts",
        "description": "列出台式机配件（显卡/CPU/内存/固态/主板/电源/机箱/散热）的型号和价格链接。",
        "parameters": {"type": "object", "properties": {
            "kind": {"type": "string",
                     "enum": ["gpu", "cpu", "ram", "ssd", "storage",
                              "motherboard", "psu", "case", "cooler"],
                     "description": "配件类别。显卡=gpu CPU=cpu 内存=ram 固态=ssd"},
        }, "required": ["kind"]}}},
]


# ══════════════════════════════════════════════════════════════════
# 工具实现（纯数据，不猜意图）
# ══════════════════════════════════════════════════════════════════

def _fmt_one(o, with_review=False):
    """一台机器 → 给模型看的一行（含链接）。"""
    bits = [o.get("name") or ""]
    if o.get("price"):
        bits.append("¥%g" % o["price"])
    if AP.CAT_CN.get(o.get("cat") or ""):
        bits.append(AP.CAT_CN[o["cat"]])
    if o.get("spec"):
        bits.append(str(o["spec"])[:60])
    if o.get("url"):
        bits.append(o["url"])
    line = " | ".join(bits)
    if with_review:
        dn = o.get("derivedNotes") or []
        ps = [str(x.get("text")) for x in dn
              if x.get("kind") == "pro" and x.get("text")]
        cs = [str(x.get("text")) for x in dn
              if x.get("kind") == "con" and x.get("text")]
        if ps:
            line += "\n    好处：" + "；".join(ps)[:160]
        if cs:
            line += "\n    短板：" + "；".join(cs)[:160]
        if o.get("warrantyYears"):
            line += "\n    质保：%s 年" % o["warrantyYears"]
    return line


def t_search_models(keyword=None, budget=None, cat=None, limit=15,
                    with_review=False, exclude=None):
    """搜机型。纯筛选，不做任何"用户想干嘛"的判断。

    🔴 2026-12-01：**支持排除项（exclude）。**
        实测「预算9000，打游戏，不要amd」→ 工具没有排除参数，
        结果推了「拯救者R7000P（锐龙9 8940HX）」—— 用户明说不要 AMD。
        模型没说错，是工具不给我表达这件事的入口。

    🔴 2026-12-01：**返回短序号，不发长 id、不发 url。**

      用户要求：「代码只干一件事，把模型的回答加工成结构化数据，
                用哪个代码去结构化输出，模型去挑选」

      第一版把整行 `名字 | ¥价 | 配置 | https://...` 喂给模型 → 模型原样抄，
      一轮 24 秒。第二版给长 id（spec-parsed-jd-lenovo-xiaoxinpro16-u5-336h-24g-1t-20），
      模型挑 15 台要把这 15 个 id 全回传一遍 → 27 秒，而且它抄错过。

      现在：每台只给一个序号 `n`（1,2,3…）。模型挑完只要说
      `show_table(n=[1,3,5])`，几个数字而已。
      → 模型管挑（它的强项），代码管查回真实数据和渲染（代码的强项）。
      → 模型省 token，还不会把 id 抄错。
    """
    AP.build_index()
    pool = AP.build_index()["pool"]

    hit = pool
    if cat in ("thin", "gaming"):
        hit = [o for o in hit if (o.get("cat") or "") == cat]
    if budget:
        try:
            b = int(budget)
            hit = [o for o in hit if (o.get("price") or 9e9) <= b]
        except (TypeError, ValueError):
            pass
    if keyword:
        kw = str(keyword).strip()
        # ① 先按品牌全量（含子系列：拯救者/小新/ThinkBook）
        by_brand = AP.brand_models(kw)
        if by_brand:
            ids = {o.get("id") for o in by_brand}
            hit = [o for o in hit if o.get("id") in ids]
        else:
            # ② 按名字智能匹配（lookup_by_name 处理「小新16」→「小新 Pro 16」
            #    这种口语简称，也处理型号数字不误命中内存容量）
            named = AP.lookup_by_name(kw, 40)
            if named:
                ids = {o.get("id") for o in named}
                hit = [o for o in hit if o.get("id") in ids]
            else:
                # ③ 兜底：去空格子串（型号/显卡类关键词，如 RTX5060）
                kl = re.sub(r"\s+", "", kw.lower())
                hit = [o for o in hit
                       if kl in re.sub(r"\s+", "",
                                       ((o.get("name") or "") + (o.get("spec") or "")
                                        + str(o.get("gpuModel") or "")).lower())]

    # 🔴 排除项（不要amd / 不要联想 / 不要nvidia）
    #    用户明确排除的，一台都不能出现在结果里。
    if exclude:
        if isinstance(exclude, str):
            exclude = [exclude]
        ex = [str(x).strip().lower() for x in exclude if str(x).strip()]

        def _banned(o):
            blob = ((o.get("name") or "") + " " + (o.get("spec") or "") + " "
                    + str(o.get("gpuModel") or "") + " "
                    + str(o.get("chip") or "") + " "
                    + (o.get("brand") or "")).lower()
            for e in ex:
                if e in ("amd", "锐龙", "ryzen") and re.search(
                        r"amd|ryzen|锐龙|radeon", blob):
                    return True
                if e in ("intel", "英特尔", "酷睿") and re.search(
                        r"intel|酷睿|英特尔|core i|ultra\s*\d", blob):
                    return True
                if e in ("nvidia", "英伟达") and re.search(
                        r"nvidia|rtx|gtx|geforce", blob):
                    return True
                if e not in ("amd", "锐龙", "ryzen", "intel", "英特尔",
                             "酷睿", "nvidia", "英伟达") and e in blob:
                    return True
            return False

        hit = [o for o in hit if not _banned(o)]

    # 有预算 → 按贴近预算排（用户说"8000左右"不是"8000以下最便宜的先"）
    if budget:
        try:
            b = int(budget)
            hit = sorted(hit, key=lambda o: abs((o.get("price") or 0) - b))
        except (TypeError, ValueError):
            pass
    else:
        hit = sorted(hit, key=lambda o: o.get("price") or 9e9)

    n = max(1, min(int(limit or 15), 40))
    shown = hit[:n]
    if not shown:
        return json.dumps({"total": 0, "items": [],
                           "note": "库里没有符合条件的机型"}, ensure_ascii=False)

    # 记下这批，供 show_table 用序号引用
    _set_last_items(shown)

    items = []
    for i, o in enumerate(shown, 1):
        it = {"n": i, "name": o.get("name"), "price": o.get("price"),
              "cat": AP.CAT_CN.get(o.get("cat") or "", o.get("cat")),
              "spec": str(o.get("spec") or "")[:60],
              # 🔴 2026-12-01：**必须给 url。**
              #    实测 22:06：用户问「要笔记本，预算6500」，模型推了
              #    MateBook D 16 / MagicBook Pro / 小新 Pro 三台，
              #    **三条链接全是同一个** item.jd.com/100403249096.html。
              #
              #    根因是我的设计漏洞：工具为了省 token 故意不发 url，
              #    但提示词又要求"每台都要带链接" → 模型只能编，
              #    于是把它记住的那一个链接套给了所有机型。
              #    第三台「小新 Pro 酷睿Ultra 5 125H」更是库里根本没有的机型。
              #
              #    这不是模型的错 —— 需求矛盾：不给数据又要求输出。
              #    url 是一条长字符串，但**它是事实，不能靠模型猜**。
              "url": o.get("url") or ""}
        if with_review:
            dn = o.get("derivedNotes") or []
            it["pro"] = [str(x.get("text")) for x in dn
                         if x.get("kind") == "pro" and x.get("text")][:4]
            it["con"] = [str(x.get("text")) for x in dn
                         if x.get("kind") == "con" and x.get("text")][:4]
        items.append(it)
    return json.dumps({
        "total": len(hit), "shown": len(items),
        "sorted_by": ("贴近预算" if budget else "价格从低到高"),
        "items": items,
        "hint": "要列给用户看就调 show_table(n=[序号...])",
    }, ensure_ascii=False)


def t_get_model(name):
    """取某台完整参数。"""
    AP.build_index()
    cands = AP.lookup_by_name(name or "", 5)
    if not cands:
        cands = AP.brand_models(name or "")
    if not cands:
        return "库里没找到「%s」。" % (name or "")
    o = cands[0]
    dn = o.get("derivedNotes") or []
    ps = [str(x.get("text")) for x in dn
          if x.get("kind") == "pro" and x.get("text")]
    cs = [str(x.get("text")) for x in dn
          if x.get("kind") == "con" and x.get("text")]
    out = [AP.fmt_offer(o, full=True)]
    if ps:
        out.append("好处：" + "；".join(ps))
    if cs:
        out.append("短板：" + "；".join(cs))
    if len(cands) > 1:
        out.append("（另有相近机型：%s）"
                   % "、".join((c.get("name") or "")[:18] for c in cands[1:4]))
    return "\n".join(out)


def t_stats(field, keyword=None):
    """统计。"""
    AP.build_index()
    idx = AP.build_index()
    pool = idx["pool"]
    from collections import Counter
    if keyword:
        # 🔴 2026-12-01：**匹配前统一去空格。**
        #    gpuModel 里是「RTX 5060」（带空格），用户/模型传的是「RTX5060」，
        #    原来直接子串比 → 匹配不到 → 41 台被过滤成 33 台，
        #    模型照着这个错数字回答，还自称"全库统计"。
        #    凡是型号类的比较都要去空格（RTX 5060 / RTX5060 / rtx 5060）。
        kl = re.sub(r"\s+", "", str(keyword).lower())
        pool = [o for o in pool
                if kl in re.sub(r"\s+", "",
                                ((o.get("name") or "") + (o.get("spec") or "")
                                 + str(o.get("gpuModel") or "")
                                 + str(o.get("chip") or "")
                                 + (o.get("brand") or "")).lower())]

    if field == "brand":
        c = Counter((o.get("brand") or "未知") for o in pool)
        return "共 %d 台，品牌分布：%s" % (
            len(pool), "、".join("%s %d 台" % (k, v) for k, v in c.most_common(15)))
    if field == "cat":
        c = Counter(AP.CAT_CN.get(o.get("cat") or "", o.get("cat") or "未知")
                    for o in pool)
        return "共 %d 台，品类分布：%s" % (
            len(pool), "、".join("%s %d 台" % (k, v) for k, v in c.most_common()))
    if field == "gpu":
        c = Counter(AP.norm_gpu(o.get("gpuModel")) for o in pool)
        c.pop("", None)
        return "共 %d 台，显卡分布：%s" % (
            len(pool), "、".join("%s %d 台" % (k, v) for k, v in c.most_common(15)))
    if field == "cpu":
        c = Counter(str(o.get("chip") or "").strip() for o in pool)
        c.pop("", None)
        return "共 %d 台，CPU 分布：%s" % (
            len(pool), "、".join("%s %d 台" % (k, v) for k, v in c.most_common(15)))
    if field == "price":
        ps = sorted(o["price"] for o in pool if o.get("price"))
        if not ps:
            return "没有价格数据。"
        return ("共 %d 台，价格 ¥%g ~ ¥%g，中位 ¥%g，平均 ¥%.0f"
                % (len(ps), ps[0], ps[-1], ps[len(ps) // 2],
                   sum(ps) / len(ps)))
    return "不支持的统计字段：%s" % field


def t_list_parts(kind):
    """列配件。"""
    items, label = AP.lookup_parts(kind, None)
    if not items:
        return "没有「%s」的配件数据。" % kind
    lines = ["%s配件 %d 个：" % (label, len(items))]
    for x in items[:40]:
        pr = x.get("price")
        lines.append("%s | %s | %s" % (
            x.get("name") or "",
            ("¥%g" % pr) if pr else "-",
            x.get("url") or ""))
    return "\n".join(lines)


def t_show_table(n=None, ids=None, with_review=False):
    """渲染表格。返回值带特殊标记，answer() 会把它直接展示给用户。

    🔴 用户要求：「代码只干一件事，把模型的回答加工成结构化数据，
                  用哪个代码去结构化输出，模型去挑选」

      · 模型只挑「第几台」或给名字 —— 这是它擅长的判断
      · 表格、链接、价格由代码生成 —— 代码不会抄错

    n 是 search_models 返回的序号（模型只需传 [1,3,5]，几个数字，很省 token）。
    ids 兼容各种写法（id / 名字 / url / url 数字），模型想怎么给都行。
    """
    picked = []

    # ① 优先按序号（最省 token，也最不容易抄错）
    if n:
        if isinstance(n, (int, str)):
            n = [n]
        base = _last_items()
        for x in n:
            try:
                i = int(x)
            except (TypeError, ValueError):
                continue
            if 1 <= i <= len(base):
                picked.append(base[i - 1])

    # ② 再用 ids 补（模型给了确切名字/ID 时）
    if ids:
        if isinstance(ids, str):
            ids = [v.strip() for v in ids.split(",") if v.strip()]
        for o in _resolve_any(ids):
            if str(o.get("id")) not in {str(p.get("id")) for p in picked}:
                picked.append(o)

    if not picked:
        return ("没匹配到机型。请先调 search_models 拿到候选，"
                "再用 show_table(n=[序号]) 挑。")
    # 🔴 2026-12-01：**把挑中的机型挂出来，给 agent_pure 收集成结构化 cards。**
    #    用户要求「结构化输出交给代码，模型只负责挑选数据」。
    #    模型挑的是"第几台"，代码这边既渲染表格、又产出结构化数据，
    #    前端拿到 cards 就能自己排版（卡片/列表/移动端随便换），
    #    不用去解析 markdown 表格。
    _set_last_picked(picked)
    return "$$TABLE$$" + render_table_by_obj(picked, with_review=with_review)


def _resolve_any(vals):
    """把模型给的任意标识（id / 名字 / url / url 数字）解析成池子里的机型。"""
    AP.build_index()
    pool = AP.build_index()["pool"]
    by_id = {str(o.get("id")): o for o in pool}
    out, seen = [], set()
    for v in vals:
        s = str(v or "").strip()
        if not s:
            continue
        o = by_id.get(s)
        if o is None:
            # URL 里的数字 → 在 url 里找
            m = re.search(r"(\d{6,})", s)
            if m:
                num = m.group(1)
                for x in pool:
                    if num in str(x.get("url") or ""):
                        o = x
                        break
        if o is None:
            # 当名字查
            cands = AP.lookup_by_name(s, 3)
            if cands:
                o = cands[0]
        if o is None:
            # 名字片段兜底
            sl = s.lower()
            for x in pool:
                if sl and sl in (x.get("name") or "").lower():
                    o = x
                    break
        if o is not None and str(o.get("id")) not in seen:
            seen.add(str(o.get("id")))
            out.append(o)
    return out


TOOL_IMPL = {
    "search_models": t_search_models,
    "get_model": t_get_model,
    "stats": t_stats,
    "list_parts": t_list_parts,
    "show_table": t_show_table,
}


# ══════════════════════════════════════════════════════════════════
# 结构化渲染：模型挑完，代码负责排版
# ══════════════════════════════════════════════════════════════════

def render_table(ids, with_review=False):
    """按机型 id 列表渲染成 markdown 表格。"""
    AP.build_index()
    by_id = {str(o.get("id")): o for o in AP.build_index()["pool"]}
    picked = [by_id[str(i)] for i in ids if str(i) in by_id]
    return render_table_by_obj(picked, with_review=with_review)


def render_table_by_obj(picked, with_review=False):
    """按机型对象列表渲染 markdown 表格。

    🔴 这就是用户说的「代码只干一件事：把模型的回答加工成结构化数据」。
      模型说"我要这几台" → 代码查回真实数据 → 渲染表格。
      模型不用背 url，代码不会挑错机型。
    """
    if not picked:
        return ""
    if with_review:
        lines = ["| 机型 | 到手价 | 配置 | 好处 | 短板 |",
                 "|---|---|---|---|---|"]
        for o in picked:
            dn = o.get("derivedNotes") or []
            ps = "；".join(str(x.get("text")) for x in dn
                          if x.get("kind") == "pro" and x.get("text"))[:60]
            cs = "；".join(str(x.get("text")) for x in dn
                          if x.get("kind") == "con" and x.get("text"))[:60]
            lines.append(_row(o, ps, cs))
        return "\n".join(lines)
    lines = ["| 机型 | 到手价 | 配置 |", "|---|---|---|"]
    for o in picked:
        lines.append(_row(o))
    return "\n".join(lines)


def _row(o, pro="", con=""):
    # 🔴 2026-12-01：用 display_name，不用原始 name。
    #    原始名字把价格写在括号里（「…/14.6"/¥6299」），
    #    同型号不同版本（触控/非触控）看不出区别 —— 用户实测提出来的。
    nm = AP.display_name(o).replace("|", "/")
    u = o.get("url") or ""
    pr = o.get("price")
    # ⚠️ 不要用 [:60] 硬切（会把「100% DCI-P3」切成「100」）
    sp = AP._short_spec(o.get("spec"), 60).replace("|", "/")
    cell = "[%s](%s)" % (nm, u) if u else nm
    prs = ("¥%g" % pr) if pr else "-"
    if pro or con:
        return "| %s | %s | %s | %s | %s |" % (
            cell, prs, sp, (pro or "-").replace("|", "/"),
            (con or "-").replace("|", "/"))
    return "| %s | %s | %s |" % (cell, prs, sp)
