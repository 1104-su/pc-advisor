import json
import os
import sys
import time
import traceback
import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

# 🔴 2026-11-26 修：**强制 stdout/stderr 用 UTF-8**。
#
#    实测：Windows 控制台默认 GBK，下面的启动横幅里有 ⚠️（U+26A0），
#    GBK 编码不了 → 直接 UnicodeEncodeError，服务起不来。
#
#    之前没暴露是因为启动时带了 PYTHONIOENCODING=utf-8；
#    换了启动方式（Start-Process 不继承）就崩了。
#
#    所以不依赖外部环境变量，在代码里写死。
#    errors="replace" 是双保险 —— 万一还有别的怪字符，
#    宁可显示成 ? 也不能让服务起不来。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent
import core

BASE = os.path.dirname(os.path.abspath(__file__))

# ── 运行配置（2026-11-13 为"别人连我这台"改的，全部走环境变量）─────────
# 原来 PORT 写死 7860、只绑 127.0.0.1 —— 组内其他人和测试同学都连不上。
# 现在：
#   PORT        换个端口
#   HOST        0.0.0.0 = 允许外部访问（等同 --lan）
#   ACCESS_CODE 设了就要带访问码（公网暴露时**务必设**，否则谁都能刷你的显卡）
#   MODEL / OLLAMA_HOST  见 agent.py
PORT = int(os.environ.get("PORT", "7860") or 7860)
HOST = (os.environ.get("HOST") or "").strip()
ACCESS_CODE = (os.environ.get("ACCESS_CODE") or "").strip()

# 进程启动时间戳（秒）。用于 /api/health 判断「代码是不是比进程新」。
# Windows 上没有 /proc，所以自己记一个。
_PROC_START_TS = time.time()

LOG_DIR = os.path.join(BASE, "logs")
os.makedirs(LOG_DIR, exist_ok=True)


# 🔴 2026-12-01：**按用户保存对话历史**，供模型理解「前五台」「这几台」这类指代。
#    前端没有保存聊天记录，所以历史在后端维护（前端不用改，刷新也能接上）。
#    只留最近 16 条（8 轮），多了会撑大提示词、拖慢响应。
#    进程重启就清空 —— 对话上下文本来就是会话级的。
_HIST = {}
_HIST_MAX = 16


def _clean_uid(v):
    """客户端标识：只留字母数字和 -_，最长 32。

    为什么要有：测试同学和我都连同一台服务，日志里必须分得清是谁的一轮，
    否则收上来的样本没法按人排查（也没法回滚某个人的坏数据）。
    不做成"账号"——不收集任何个人信息，就是个随机串，用户自己也可以改成昵称。
    """
    v = (v or "").strip()
    v = "".join(ch for ch in v if ch.isalnum() or ch in "-_")
    return v[:32] or "anon"


def log_event(rec):
    """一次请求一行 JSON，方便按时间 grep / jq 排查。"""
    rec["ts"] = datetime.datetime.now().isoformat(timespec="milliseconds")
    path = os.path.join(LOG_DIR, "chat-%s.log" % datetime.date.today().isoformat())
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    # 控制台也打一行，方便看实时
    flag = "!" if rec.get("issues") or not rec.get("ok", True) else " "
    print("%s %-9s %-8s %s" % (flag, rec.get("stage", "-"), rec.get("ms", "-"), (rec.get("text") or "")[:40]))


def slim_result(r):
    out = {"stage": r.get("stage"), "reply": r.get("reply", ""), "slots": r.get("slots", {}),
           "asked": r.get("asked", []), "focus": r.get("focus"),
           "focusName": r.get("focusName")}
    # 🔴 2026-12-01：**把工具调用记录投影出去**。
    #    排查"模型有没有真的查数据"全靠这个：tools_used 为空
    #    说明模型这轮是凭印象答的，数字必然不可信。
    if r.get("tools_used") is not None:
        out["tools"] = [t.get("tool") for t in r["tools_used"]]
    if r.get("tools_offered") is not None:
        out["tools_offered"] = r["tools_offered"]
    if r.get("tool_rounds") is not None:
        out["rounds"] = r["tool_rounds"]
    # 🔴 2026-12-01：**把结构化卡片投影出去**（用户要求）。
    #
    #    背景：前端同事只能改前端，但原来这里只给一个 reply 字符串，
    #    前端只能解析 markdown 表格，版式根本改不动 ——
    #    因为 pure 版重构时把接口从"结构化数据"退化成了"一段文本"。
    #
    #    cards 里每台都有 name/price/url/spec/pro/con，
    #    前端可以直接渲染成卡片、列表、移动端布局，不用管 markdown。
    #    这些字段**全部由代码填**（模型只负责挑第几台）。
    if r.get("cards"):
        out["cards"] = r["cards"]
    # 🔴🔴 2026-11-27 修：**known 必须投影出去**。
    #    没投影的话前端拿不到累积状态，下一轮 POST 回来 known=null，
    #    多轮上下文全丢。实测序列：
    #      「要好点的显卡训练模型」→ RTX 5070 ✓
    #      「我预算只有8000」      → 走 clarify 又问品类（known 丢了）
    #    build_pc / clarify 的延续全靠 known 里的 _majorName/_wantDgpu 等。
    if r.get("known"):
        out["known"] = r["known"]
    # 🔴 2026-11-17：`seen` 必须投影出去。
    #    原来漏了这一栏，前端只能从 kernel.ranked 自己攒 ——
    #    而 fit / followup 分支没有 kernel.ranked，于是前端 seen 一直是空。
    #    后果（用户实测）：问过 MateBook D16（fit 分支）→ 说「换一台」
    #    → 前端 seen 是空的 → 后端又把 MateBook 推一遍。
    #    后端 run() 现在会把 focus 累积进 seen，这里原样传出去即可。
    if r.get("seen"):
        out["seen"] = r["seen"]
    # 后端给的「下一步可以做什么」按钮。前端渲染成 chips 直接发，
    # 不让用户打「1/2/3」——那正是 2026-11-12 死循环的入口。
    if r.get("suggest"):
        out["suggest"] = r["suggest"]
    if r.get("stage") == "recommend":
        res = r.get("result", {})
        # 固定字段版回答（2026-11-13）：前端主视图改成"结论 + 字段卡"，
        # 正文 reply 退到「详细说明」折叠里。两边的数字同源于 result。
        if r.get("answer"):
            out["answer"] = r["answer"]
        out["kernel"] = {
            "mode": r.get("mode"),
            "dataAsOf": r.get("dataAsOf"),
            "warnings": r.get("warnings", []),
            "questions": r.get("questions", []),
            "untraceable": r.get("untraceable_numbers", []),
            "outside": r.get("outside_products", []),
            "fabricated": r.get("fabricated_words", []),
            "ranked": [{
                "id": x.get("id"), "name": x["name"], "price": x["price"], "spec": x["spec"],
                # 2026-11-27：带 url，前端候选列表要能点开详情
                "url": x.get("url"),
                "perf": x["perf"], "upgrade": x["upgrade"], "portable": x["portable"],
                "tag": x["tag"], "caution": x["caution"],
                "original": (x["subsidy"] or {}).get("original"),
                "subsidy": (x["subsidy"] or {}).get("subsidy"),
                "sources": x.get("sources", []),
                "overBudget": x.get("overBudget"),
                # 用途硬伤 + 缺数据标记：前端要标出来，不能只靠正文那句话
                "blockers": x.get("blockers") or [],
                "noPerfData": x.get("noPerfData"),
                # 🔴 2026-11-12 给前端补的三个字段：
                #   hasReview=False 的机器只能报参数，卡片上必须有"仅参数"标识，
                #   否则用户会把它当成"推荐度最高的好机器"（库里 97 台里 75 台是这种）。
                "hasReview": bool(x.get("hasReview")),
                # 🔴 2026-11-13：这里原来写 `x.get("weightKg")` —— 而 core 那边
                #    已经改成 effective_weight 了。于是**前端拿到的仍是 null**，
                #    右栏和前端卡片会说"没记"，跟正文的「1.48kg 偏重」打架。
                #    这是「同一条判据在多处各写一遍」的第 8 次复现 —— 投影层
                #    必须跟着源头走，不能自己再判一遍。
                "weightKg": core.effective_weight(x),
                "ram": x.get("ram"),
            } for x in res.get("ranked", [])],
        }
    elif r.get("stage") == "clarify":
        out["missing"] = r.get("missing", [])
    elif r.get("stage") == "followup":
        out["focus"] = r.get("focus")
        out["outside"] = r.get("outside_products", [])
        out["dataAsOf"] = r.get("dataAsOf")
    # 追问 / 把不匹配说清 / 对比 / 翻完 —— 这些回答只有一两句事实，
    # 也套同一个"结论 + 字段"的壳（2026-11-13：用户要求每次回答都是规范格式）。
    # ⚠️ 这里**不新造任何事实**：headline 就是正文本身，rows 只补"说的是哪台"。
    if r.get("stage") in ("followup", "fit", "compare", "exhausted") and r.get("reply"):
        rows = []
        if r.get("focusName"):
            # _LINKIFY_ROWS
            # 🔴 2026-11-30：**「机型」行也要带链接**（用户反馈）。
            #
            #    接口返回的 rows 里「机型」是纯名字：
            #      机型: 天选6 Pro 锐龙版      ← 点不了
            #    headline 有链接（run() 出口加的），但 rows 是这里构的。
            #
            #    统一走 agent._linkify_models，和 headline / reply 用同一套规则。
            try:
                _fn = agent._linkify_models(r["focusName"])
            except Exception:
                _fn = r["focusName"]
            rows.append({"k": "机型", "v": _fn})
        if r.get("dataAsOf"):
            rows.append({"k": "数据快照", "v": str(r["dataAsOf"])})
        out["answer"] = {"headline": r["reply"], "rows": rows, "gaps": [],
                         "blocks": [], "candidates": [], "warnings": [],
                         "inline": True}
    return out


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8",
              extra=None):
        """发响应。

        extra: 额外的响应头（dict）。2026-11-21 加，为了给静态文件
               设 Cache-Control（默认 no-store 对 CSS/JS 太保守，
               每次刷新都重新下载）。
        """
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # 默认 no-store（API 响应不许缓存）；静态文件用 extra 覆盖
        if extra and "Cache-Control" in extra:
            self.send_header("Cache-Control", extra["Cache-Control"])
        else:
            self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            if k != "Cache-Control":
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    # ── 访问控制（2026-11-13）─────────────────────────────────────────
    # 公网暴露时服务端要有一道门。做法刻意简单：一个共享访问码，
    # 前端从 ?k=xxx 拿到后存 localStorage，之后每次请求带 X-Access-Code 头。
    # 不是账号体系（PRD 明确不做），只是"别让陌生人拿你的显卡当免费 API"。
    def _uid(self, qs=None):
        u = self.headers.get("X-Client-Id")
        if not u:
            try:
                u = (qs or {}).get("u", [""])[0]
            except Exception:
                u = ""
        return _clean_uid(u)

    def _gate(self, qs=None):
        """返回 True 表示放行；不放行时已经回过 401。"""
        if not ACCESS_CODE:
            return True
        given = self.headers.get("X-Access-Code") or ""
        if not given:
            try:
                given = (qs or {}).get("k", [""])[0]
            except Exception:
                given = ""
        if given == ACCESS_CODE:
            return True
        self._send(401, json.dumps(
            {"error": "需要访问码", "hint": "用带 ?k=访问码 的链接打开"},
            ensure_ascii=False))
        return False

    def do_GET(self):
        path = urlparse(self.path).path
        qs = parse_qs(urlparse(self.path).query)
        # 页面本身不挡（挡了连输入访问码的机会都没有），只挡数据接口
        if path.startswith("/api/") and not self._gate(qs):
            return
        if path in ("/", "/index.html", "/wizard.html"):
            # 🔴 2026-11-27 加 /wizard.html：选机向导（一步步点选项）
            #    ⚠️ 要按 path 选文件 —— 原来的写法条件里加了 wizard.html
            #    但 open 仍写死 index.html，访问 /wizard.html 返回的是主对话页
            _html = "wizard.html" if path == "/wizard.html" else "index.html"
            with open(os.path.join(BASE, _html), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/favicon.ico":
            # 2026-11-21：浏览器默认会请求，返回 204 避免日志噪音
            self._send(204, b"", "image/x-icon")
        elif path.startswith("/static/"):
            # 🔴 2026-11-21：静态文件（CSS/JS）拆出来了。
            #
            #    为什么拆：原来 CSS 702 行 + JS 856 行全内联在 index.html 里
            #    （1660 行 / 91KB），编辑器没语法高亮、git diff 不可读、
            #    CSS 里积累了 2 个 :root 和 68 处硬编码颜色。
            #    拆成 style.css / app.js / refresh.js 后，浏览器能缓存，
            #    改样式不用动 Python。
            #
            #    ⚠️ 安全：必须防目录穿越（../ 读出项目文件）。
            #    做法：规范化后确认仍在 static/ 目录内。
            rel = path[len("/static/"):]
            fpath = os.path.normpath(os.path.join(BASE, "static", rel))
            static_root = os.path.normpath(os.path.join(BASE, "static"))
            if not fpath.startswith(static_root + os.sep):
                self._send(403, "forbidden", "text/plain; charset=utf-8")
                return
            ext = os.path.splitext(fpath)[1].lower()
            ctype = {".css": "text/css; charset=utf-8",
                     ".js": "application/javascript; charset=utf-8",
                     ".html": "text/html; charset=utf-8",
                     ".json": "application/json; charset=utf-8",
                     ".svg": "image/svg+xml",
                     ".png": "image/png",
                     ".ico": "image/x-icon"}.get(
                         ext, "application/octet-stream")
            try:
                with open(fpath, "rb") as f:
                    data = f.read()
                # CSS/JS 带缓存头（改文件名才能刷新，所以用 must-revalidate）
                self._send(200, data, ctype,
                           extra={"Cache-Control": "no-cache, must-revalidate"})
            except FileNotFoundError:
                self._send(404, "not found", "text/plain; charset=utf-8")
            except Exception as e:
                self._send(500, str(e)[:80], "text/plain; charset=utf-8")
        elif path == "/api/health":
            try:
                import urllib.request
                # 🔴 2026-12-02：**不再硬编码 Ollama 地址。**
                #    和 agent_pure.OLLAMA 用同一个环境变量，
                #    换机器/换端口时只改一处。
                _oll = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
                with urllib.request.urlopen(_oll + "/api/version",
                                            timeout=5) as r:
                    v = json.loads(r.read().decode()).get("version")
                # 🔴 2026-12-01：**带上进程真实状态**，排查"改了代码没生效"。
                #    实测踩过：服务跑着旧代码/旧模式，用户测了一下午白测。
                #    这里直接报出 WB_MODE、模块文件、是否有工具架构。
                _info = {"ok": True, "ollama": v,
                         "mode": os.environ.get("WB_MODE") or "(unset→rule)",
                         "model": os.environ.get("MODEL") or "(unset)"}
                try:
                    import agent_pure as _ap
                    _info["pure_file"] = _ap.__file__
                    _info["pure_mtime"] = int(os.path.getmtime(_ap.__file__))
                    _info["has_tools"] = hasattr(_ap, "_chat_tools")
                    _info["has_old_extract"] = hasattr(_ap, "extract")
                    # 🔴 2026-12-02：**直接报出"代码比进程新"。**
                    #
                    #    这个坑踩了不止一次：改了代码、服务还在跑旧的，
                    #    测了半天以为是逻辑问题，其实是没重启。
                    #    （刚才 cards 兜底就是这样：直接调 answer() 有 5 张卡，
                    #      走服务是 0 张，因为进程用的还是旧字节码。）
                    #
                    #    进程启动时间 vs 模块文件 mtime，一眼看出该不该重启。
                    try:
                        _proc_start = os.path.getmtime("/proc/self")
                    except OSError:
                        _proc_start = _PROC_START_TS
                    _info["proc_started"] = int(_proc_start)
                    _info["code_newer_than_proc"] = bool(
                        os.path.getmtime(_ap.__file__) > _proc_start)
                except Exception as _e2:
                    _info["pure_err"] = repr(_e2)[:80]
                self._send(200, json.dumps(_info))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "err": str(e)[:80]}))
        elif path == "/api/stats":
            # 演示页顶部要显示"库里到底有多少台" —— 这个数不能写死在 HTML 里，
            # 否则数据一更新页面就说谎。这里现算。
            #
            # 🔴 2026-11-12 起用 **merged_offers()**（人工层 + 京东采集池），
            # 不再是只用 prices.json 那 22 台。用户看到的"只有 22 台"就是这个差别。
            # 同时必须把「其中多少台只有参数、没人写过评价」一起报出去 ——
            # 只报总数会让用户以为 100 台都能答"值不值得买"。
            try:
                offers = agent.core.merged_offers()
                ms = agent.core.merge_stats()
                by_cat = {}
                for o in offers:
                    k = o.get("cat")
                    by_cat[k] = by_cat.get(k, 0) + 1
                self._send(200, json.dumps({
                    "ok": True,
                    "total": len(offers),
                    "reviewed": ms.get("base"),
                    "noReview": ms.get("poolNoReview"),
                    "withPerf": sum(1 for o in offers if o.get("perf") is not None),
                    "noPerf": sum(1 for o in offers if o.get("perf") is None),
                    "priceConflicts": ms.get("priceConflicts") or [],
                    "byCat": [{"cat": k, "name": agent.core.CAT_NAMES.get(k, k),
                               "n": by_cat[k]} for k in
                              ("thin", "gaming", "desktop", "upgrade") if k in by_cat],
                    "dataAsOf": agent.core.data_as_of(),
                }, ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "err": str(e)[:120]},
                                           ensure_ascii=False))
        elif path == "/api/refresh/status":
            # 刷新进度。jobId 为空时返回最近一次。
            try:
                import refresh_engine as RV
                jid = (qs.get("job") or [""])[0] or None
                self._send(200, json.dumps(RV.refresh_status(jid),
                                           ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                self._send(200, json.dumps({"ok": False, "err": str(e)[:200]},
                                           ensure_ascii=False))
        elif path == "/api/refresh/options":
            # 前端渲染按钮菜单用：有哪些预设、各含哪些步骤
            try:
                import refresh_engine as RV
                self._send(200, json.dumps({
                    "ok": True,
                    "presets": [{"id": k, "steps": v,
                                 "desc": [RV.STEPS[s]["desc"] for s in v]}
                                for k, v in RV.PRESETS.items()],
                    "steps": [{"id": k, "desc": v["desc"],
                               "timeout": v["timeout"]}
                              for k, v in RV.STEPS.items()],
                }, ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                self._send(200, json.dumps({"ok": False, "err": str(e)[:200]},
                                           ensure_ascii=False))
        elif path == "/api/model":
            # 单台详情：右侧「当前这台」面板用（2026-11-13）。
            # 为什么单独开一个口子，而不是让前端从上一轮的 ranked 里翻：
            #   点名问某台时（「MateBook 14 怎么样」）它根本不在这轮推荐列表里，
            #   前端手里没有它的字段，硬凑就会错位。
            # 数字全部来自 core.brief / purpose_blockers，这里只做取舍不做计算。
            try:
                qs = parse_qs(urlparse(self.path).query)
                mid = (qs.get("id") or [""])[0]
                purpose = []
                for p in (qs.get("purpose") or []):
                    purpose += [x for x in p.split(",") if x]
                o = agent.core.get_offer(mid)
                if not o:
                    self._send(200, json.dumps({"ok": False, "err": "库里没有这台"},
                                               ensure_ascii=False))
                    return
                b = agent.core.brief(o, purpose or None)
                # 🔴 caution 必须走出口清洗，否则右栏会把「小新 16SE 更值得看」
                #   这种讲别家的句子原样贴出来 —— 那正是 2026-11-12 修过的串台。
                b["caution"] = agent.core.clean_caution(o.get("caution"), o)
                b["blockers"] = agent.core.purpose_blockers(o, purpose, include_soft=True)
                b["hasReview"] = bool(o.get("hasReview"))
                # 🔴 2026-11-13：这行原来把 brief() 已经算好的重量**覆盖回 null** ——
                #    brief() 里走的是 effective_weight（含 cons 文本兜底），
                #    这里又用原始字段盖一遍，右栏于是说"没记"。
                #    第 10 处漂移，而且是"改好了又被盖回去"这种最难查的。
                b["weightKg"] = agent.core.effective_weight(o)
                b["ram"] = agent.core.ram_of(o)
                b["perf"] = o.get("perf")
                b["upgrade"] = o.get("upgrade")
                b["priceBasis"] = o.get("priceBasis")
                # 🔴 2026-11-16：前端不再显示「有没有人写过优缺点」，
                #    改显示**价格口径**（到手价 / 平台快照价）——
                #    那才是用户真正需要区分的：同一个数字含义不同。
                #    所以 priceIsEstimate 必须投影出去，否则前端判断永远是 undefined。
                b["priceIsEstimate"] = bool(o.get("priceIsEstimate"))
                self._send(200, json.dumps({"ok": True, "model": b}, ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "err": str(e)[:120]},
                                           ensure_ascii=False))
        elif path == "/api/overview":
            # 可视数据专用。**所有数字在这里算好**，前端只负责画 ——
            # 前端自己 group by / 求中位数，等于把"数字零写权限"从模型挪到了 JS 里，
            # 一样会算错、而且没人审计。
            # 只允许统计**库里真有的字段**；续航、帧数、返修率这类没有的维度，
            # 这里不返回，前端也就不许画（宪法第 2 条：没数据不能说成 0）。
            try:
                offers = agent.core.merged_offers()
                cats = ("thin", "gaming", "desktop", "upgrade")

                def _med(vals):
                    vals = sorted(vals)
                    n = len(vals)
                    if not n:
                        return None
                    mid = n // 2
                    return (vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0)

                by_cat = []
                for k in cats:
                    rows = [o for o in offers if o.get("cat") == k]
                    if not rows:
                        continue
                    prices = [o["price"] for o in rows if o.get("price")]
                    by_cat.append({
                        "cat": k, "name": agent.core.CAT_NAMES.get(k, k),
                        "n": len(rows),
                        "reviewed": sum(1 for o in rows if o.get("hasReview")),
                        "priceMin": min(prices) if prices else None,
                        "priceMax": max(prices) if prices else None,
                        "priceMedian": _med(prices),
                        "withWeight": sum(1 for o in rows
                                         if agent.core.effective_weight(o)),
                    })

                edges = [(0, 4000), (4000, 5000), (5000, 6000), (6000, 7000),
                         (7000, 8000), (8000, 10000), (10000, 10 ** 9)]
                labels = ["4000 以下", "4000–5000", "5000–6000", "6000–7000",
                          "7000–8000", "8000–10000", "1 万以上"]
                buckets = []
                for (lo, hi), lab in zip(edges, labels):
                    rows = [o for o in offers
                            if o.get("price") and lo <= o["price"] < hi]
                    buckets.append({"label": lab, "min": lo,
                                    "max": None if hi > 10 ** 8 else hi,
                                    "n": len(rows),
                                    "reviewed": sum(1 for o in rows if o.get("hasReview"))})

                # 🔴 2026-11-13：`o["weightKg"]` 原来直接取字段 —— 人工层 22 台全是 null，
                #    于是概览页说「只有采集池记了实测重量」，而它们的 cons 里明写着
                #    「1.48kg 在 14 寸里偏重」。这是判据漂移的第 9 处。
                #    统一走 core.effective_weight：结构化优先，文本兜底。
                weights = [w for w in (agent.core.effective_weight(o) for o in offers)
                           if w]
                ups = {}
                for o in offers:
                    u = o.get("upgrade")
                    if u is not None:
                        ups[int(u)] = ups.get(int(u), 0) + 1

                self._send(200, json.dumps({
                    "ok": True,
                    "dataAsOf": agent.core.data_as_of(),
                    "total": len(offers),
                    # 🔴 2026-11-16：`review` 字段保留（内部仍有消费方、测试也在用），
                    #    但**前端不再展示它**。用户要求不要暴露"人工/没人评过"。
                    #    前端改看 perf / weight 这些真实覆盖指标。
                    "review": {"reviewed": sum(1 for o in offers if o.get("hasReview")),
                               "noReview": sum(1 for o in offers if not o.get("hasReview"))},
                    "perf": {"withPerf": sum(1 for o in offers if o.get("perf") is not None),
                             "noPerf": sum(1 for o in offers if o.get("perf") is None)},
                    "weight": {"withWeight": len(weights),
                               "noWeight": len(offers) - len(weights),
                               "min": min(weights) if weights else None,
                               "max": max(weights) if weights else None,
                               # ⚠️ 人工层 22 台的结构化字段是空的，重量只在 pros/cons 里 ——
                               #    已由 effective_weight 兜底，所以这里统计的是
                               #    「能给出重量的台数」，不是「采集池有字段的台数」。
                               "note": "重量来自结构化字段或 pros/cons 里的原文；"
                                       "两边都没有的，算没记"},
                    "byCat": by_cat,
                    "priceBuckets": buckets,
                    "upgrade": [{"score": k, "n": ups[k]} for k in sorted(ups)],
                    "priceConflicts": (agent.core.merge_stats().get("priceConflicts") or []),
                }, ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "err": str(e)[:160]},
                                           ensure_ascii=False))
        elif path == "/api/demo":
            # 演示话术脚本。放后端而不是写死在前端，
            # 是为了让"页面上的示例"和"模型实际能答对的问题"永远来自同一份清单。
            self._send(200, json.dumps({
                "ok": True,
                "acts": [
                    {"title": "从零开始推荐",
                     "note": "四句话以内拿到一台具体机型 + 短板 + 到手价",
                     "turns": ["学设计的，预算 5100，要带去教室"]},
                    {"title": "追问细节不编",
                     "note": "库里没写保修年限，系统明说没有并给出着落",
                     "turns": ["学设计的，预算 5100，要带去教室", "这机器保修几年"]},
                    {"title": "问「这台行不行」",
                     "note": "不换品类、不改条件，只判用途匹配度",
                     "turns": ["学设计的，预算 5100，要带去教室", "这台行不行"]},
                    {"title": "指名问型号",
                     "note": "用户直接点名，系统认出是哪台并切过去",
                     "turns": ["华为MateBook D16怎么样"]},
                    {"title": "库里没有的型号",
                     "note": "不硬凑、不拿别的机器糊过去",
                     "turns": ["ThinkBook 14 怎么样"]},
                    {"title": "价格位置由代码算",
                     "note": "不在市场里瞎比，只报库内排名",
                     "turns": ["学设计的，预算 5100，要带去教室",
                               "这个价在市场上算什么水平"]},
                ]}, ensure_ascii=False))
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        path = urlparse(self.path).path
        # ── 数据刷新：触发 + 查询进度 ───────────────────────────────
        # 设计成"触发即返回 jobId"而不是同步等：全量抓取要 3-5 分钟，
        # HTTP 请求早超时了。前端拿到 jobId 后轮询 GET /api/refresh/status。
        if path == "/api/refresh":
            _qs = parse_qs(urlparse(self.path).query)
            if not self._gate(_qs):
                return
            try:
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            except Exception:  # noqa: BLE001
                body = {}
            try:
                import refresh_engine as RV
                r = RV.start_refresh(steps=body.get("steps") or None,
                                     preset=body.get("preset") or None)
                self._send(200 if r.get("ok") else 409,
                           json.dumps(r, ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                self._send(200, json.dumps({"ok": False, "err": str(e)[:200]},
                                           ensure_ascii=False))
            return

        if path != "/api/chat":
            self._send(404, "not found", "text/plain")
            return
        _qs = parse_qs(urlparse(self.path).query)
        if not self._gate(_qs):
            return
        t0 = time.time()
        req = {}
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            # 🔴 2026-12-02：**text 不一定是字符串，要健壮解析。**
            #
            #    实测（健壮性测试）：
            #      {"text": 12345}     → HTTP 500 'int' object has no attribute 'strip'
            #      {"text": ["a","b"]} → HTTP 500 'list' object has no attribute 'strip'
            #
            #    前端正常不会这么传，但接口暴露在公网（有隧道），
            #    任何畸形请求都不该让服务抛未捕获异常。
            _raw = body.get("text")
            if isinstance(_raw, str):
                text = _raw.strip()
            elif isinstance(_raw, (int, float)):
                text = str(_raw).strip()
            elif isinstance(_raw, (list, tuple)):
                # 数组拼成一句（兼容前端误传）
                text = " ".join(str(x) for x in _raw if x is not None).strip()
            elif _raw is None:
                text = ""
            else:
                text = str(_raw).strip()
            known = body.get("known") or None
            asked = body.get("asked") or None
            last_stage = body.get("last_stage")
            seen = body.get("seen") or None
            focus = body.get("focus") or None
            req = {"text": text, "known": known, "asked": asked,
                   "last_stage": last_stage, "seen": seen, "focus_in": focus,
                   "uid": self._uid(_qs)}
            _uid = req["uid"]
            if not text:
                # 🔴 2026-12-02：**空 text 不再返回 400。**
                #
                #    实测：'   ' 和 '\n\n\n' 都返回 HTTP 400，
                #    前端会显示「出错了」—— 用户只是多按了空格。
                #    交给模型正常回应（它会打招呼问要什么），比 400 友好。
                text = "你好"
            # 🔴 2026-12-01：**双模式切换**
            #
            #    WB_MODE=pure  → 纯模型版（模型自己调工具查数据、自己回答）
            #    WB_MODE=rule  → 原规则版（默认，兼容）
            #
            #    纯模型版的分工：
            #      数据层只管"查"（按品类/预算筛、取参数、统计）
            #      模型自己判断"要查什么、怎么答、说几句"
            #      规则一行不参与判断，也不改写模型输出
            #
            # 🔴🔴 2026-12-01：**把对话历史交给模型**（用户要求）。
            #
            #    用户原话：「为什么还是看词表？模型不能去理解吗」
            #
            #    模型靠对话历史才能理解「前五台」「这几台」「第二台」这类指代。
            #    实测（route-v10-q8）给了历史之后：
            #      「告诉我前五台」→ 自己调 search_models(keyword=联想,
            #                        budget=8000, limit=5)，参数全对
            #      「第二台和第三台比一下」→ 直接说出第二台是拯救者R9000P
            #    没有历史时它就瞎猜（问「这几台」它编了个 keyword=拯救者）。
            #
            #    前端没有保存对话记录，所以历史由**后端按 uid 维护**。
            #    这样前端不用改，刷新页面也能接上。
            import os as _os
            if _os.environ.get("WB_MODE") == "pure":
                try:
                    import agent_pure as _pure
                    _hist = _HIST.get(_uid, [])
                    r = _pure.answer(text, known=known, asked=asked,
                                     last_stage=last_stage, seen=seen,
                                     focus=focus, history=_hist,
                                     session_id=_uid)
                    # 记下这一轮，供下一轮理解指代
                    _hist = (_hist + [
                        {"role": "user", "content": text},
                        {"role": "assistant",
                         "content": (r.get("reply") or "")[:1200]},
                    ])[-16:]
                    _HIST[_uid] = _hist
                except Exception as _e:
                    print("[server] pure mode failed: %r" % _e, flush=True)
                    r = agent.run(text, known=known, asked=asked,
                                  last_stage=last_stage,
                                  seen=seen, focus=focus)
            else:
                r = agent.run(text, known=known, asked=asked,
                              last_stage=last_stage,
                              seen=seen, focus=focus)

            # 记录这一轮发生了什么，重点标出可疑项
            issues = []
            if r.get("untraceable_numbers"):
                issues.append("数字不可追溯:%s" % r["untraceable_numbers"])
            if r.get("outside_products"):
                issues.append("库外机型:%s" % r["outside_products"])
            if r.get("fabricated_words"):
                issues.append("疑似编造:%s" % r["fabricated_words"])
            if r.get("stage") == "slot_error":
                issues.append("槽位解析失败")
            if r.get("stage") == "exhausted":
                issues.append("候选已翻完")

            rec = dict(req)
            rec.update({
                "ok": True,
                "ms": int((time.time() - t0) * 1000),
                "stage": r.get("stage"),
                "slots": r.get("slots"),
                "asked_out": r.get("asked"),
                "focus_out": r.get("focus"),
                "focusName_out": r.get("focusName"),
                "picked": r.get("picked") or (r.get("ranked")[0]["name"] if r.get("ranked") else None),
                "reply": (r.get("reply") or "")[:600],
                "warnings": r.get("warnings"),
                "issues": issues,
                # 🔴 2026-12-01：把工具调用记进日志。
                #    tools 为空 = 模型这轮没查数据、凭印象答的 → 数字不可信。
                #    以后排查"答案不对"先看这个字段。
                "tools": [t.get("tool") for t in (r.get("tools_used") or [])],
                # 模型收到的轮次（调试用）：0 轮说明一次都没进工具循环
                "rounds": r.get("tool_rounds"),
            })
            if r.get("result", {}).get("ranked"):
                rec["ranked"] = [(x["name"], x["price"]) for x in r["result"]["ranked"]]
            log_event(rec)

            self._send(200, json.dumps(slim_result(r), ensure_ascii=False))
        except Exception as e:
            rec = dict(req)
            rec.update({"ok": False, "ms": int((time.time() - t0) * 1000),
                        "error": str(e)[:300],
                        "trace": traceback.format_exc()[-900:],
                        "issues": ["异常"]})
            log_event(rec)
            self._send(500, json.dumps({"error": str(e)[:200]}, ensure_ascii=False))


if __name__ == "__main__":
    import argparse
    import socket

    ap = argparse.ArgumentParser()
    ap.add_argument("--lan", action="store_true",
                    help="允许同一局域网的其他设备访问（默认只允许本机）")
    ap.add_argument("--host", default="", help="监听地址，如 0.0.0.0")
    ap.add_argument("--port", type=int, default=0, help="端口，默认 7860")
    args = ap.parse_args()

    # 优先级：命令行 > 环境变量 HOST > --lan > 只绑本机
    host = args.host or HOST or ("0.0.0.0" if args.lan else "127.0.0.1")
    if args.port:
        PORT = args.port

    def lan_ip():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        except Exception:
            return "查不到"
        finally:
            s.close()

    print("=" * 56)
    print("电脑选机助手 · 测试版")
    print("本机访问   http://127.0.0.1:%d" % PORT)
    if host == "0.0.0.0":
        print("局域网访问 http://%s:%d" % (lan_ip(), PORT))
        print("注意：同一网络下任何人打开这个地址都能用，且会占用你的显卡")
        if ACCESS_CODE:
            print("访问码     %s   （链接要带 ?k=%s）" % (ACCESS_CODE, ACCESS_CODE))
        else:
            print("⚠️  当前没有访问码。只在可信局域网这样做；")
            print("   要放到公网，先设 ACCESS_CODE 环境变量再启动。")
    else:
        print("（只允许本机访问。想让别人测，加参数 --lan 重启）")
    print("模型       %s @ %s" % (agent.MODEL, agent.API))
    print("日志       %s" % LOG_DIR)
    print("按 Ctrl+C 停止")
    print("=" * 56)
    # _PURE_WARMUP
    # 2026-12-01：纯模型版启动时预热一下，
    # 省掉首次调用的 7 秒模型加载。
    #
    # 🔴 2026-12-01：**函数名写错了 —— `_build_index` 不存在，正确是 `build_index`。**
    #    启动日志实测：
    #      [server] 预热失败 AttributeError("module 'agent_pure' has no
    #                attribute '_build_index'")
    #    被下面的 except 吞掉，所以一直没人发现 —— 预热从来没生效过，
    #    每轮重启后第一句话都要白等 7 秒。
    if os.environ.get("WB_MODE") == "pure":
        try:
            import agent_pure as _ap
            _ap.build_index()
            if _ap.warmup():
                print("[server] 纯模型版已预热", flush=True)
        except Exception as _e:
            print("[server] 预热失败 %r" % _e, flush=True)
    ThreadingHTTPServer((host, PORT), H).serve_forever()
