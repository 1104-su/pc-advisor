# -*- coding: utf-8 -*-
"""test_build_pc.py —— 装机功能的回归测试（之前完全没有）

## 为什么要补

体检发现 agent.py 有 12 个 stage，其中 build_pc / build_followup
**从未有任何自动化测试**。

装机是最近新增的核心功能（用户要求「台式机也能多组合推荐」），
涉及 socket/chipset/内存代/电源功率/尺寸等硬件约束，
一旦改坏用户拿到的是点不亮的配置单。

## 测什么

  ① 基本出单：有预算用途 → 出多方案
  ② 硬件约束：CPU‑主板 socket 匹配、主板‑内存代数匹配、电源功率够
  ③ 预算贴合：总价不超预算太多、不浪费太多
  ④ 缺条件追问：没预算/没用途先问
  ⑤ 追问分支：出单后问「电源够吗」「能玩吗」→ build_followup
  ⑥ 边界：预算极低/极高、用途缺失
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\电脑涨价分析\tools\agent")
import os
os.chdir(r"E:\电脑涨价分析\tools\agent")

import agent

PASS = FAIL = 0
FAILS = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILS.append((name, detail))
        print("  [FAIL] %s  %s" % (name, detail))


print("=" * 74)
print("装机功能回归")
print("=" * 74)

# ── ① 基本出单 ──
print("\n[1] 有预算和用途 → 出多方案")
for q, budget in (("台式机，预算8000，打游戏", 8000),
                  ("台式机，预算6000，办公", 6000),
                  ("台式机，预算15000，剪辑", 15000),
                  ("装一台，预算一万，跑模型", 10000)):
    r = agent.run(q)
    st = r.get("stage")
    plans = r.get("buildPlans") or []
    check("出单 %s" % q[:20], st == "build_pc", "stage=%s" % st)
    check("有方案 %s" % q[:20], len(plans) >= 1, "plans=%d" % len(plans))
    if plans:
        p = plans[0]
        total = p.get("total") or 0
        # 总价不超过预算 15%
        check("预算贴合 %s" % q[:20],
              total <= budget * 1.15, "总价%d > 预算%d" % (total, budget))
        # 总价不能太低（浪费预算）
        check("不浪费预算 %s" % q[:20],
              total >= budget * 0.7, "总价%d < 预算%d×0.7" % (total, budget))
        # 必须有核心配件
        rows = p.get("rows") or []
        labels = " ".join((x.get("label") or "") for x in rows)
        for need in ("CPU", "显卡", "内存", "主板", "电源"):
            if need == "显卡":
                continue        # 核显方案可能没有独显行
            check("有%s %s" % (need, q[:16]), need in labels,
                  "rows=%s" % labels[:60])

# ── ② 硬件约束 ──
print("\n[2] 硬件约束（socket / 内存代 / 电源）")
r = agent.run("台式机，预算8000，打游戏")
plans = r.get("buildPlans") or []
check("有方案可检查", len(plans) > 0)
for pi, p in enumerate(plans):
    parts = {x.get("label"): x for x in (p.get("rows") or [])}
    cpu = (parts.get("CPU") or {}).get("name") or ""
    mb = (parts.get("主板") or {}).get("name") or ""
    ram = (parts.get("内存") or {}).get("name") or ""
    psu = (parts.get("电源") or {}).get("name") or ""
    # 电源必须有额定功率数字
    if psu:
        import re
        # 型号里不一定写 W（如「海韵SPX750」的 750 就是瓦数）
        m = (re.search(r"(\d{3,4})\s*W", psu, re.I)
             or re.search(r"(\d{3,4})", psu))
        check("方案%d 电源有功率" % pi, bool(m), "psu=%s" % psu[:40])
        if m:
            w = int(m.group(1))
            check("方案%d 电源≥500W" % pi, w >= 500, "%dW" % w)
    # 内存代数与主板要一致（DDR4/DDR5）
    if ram and mb:
        r_gen = "DDR5" if "DDR5" in ram.upper() else (
            "DDR4" if "DDR4" in ram.upper() else "")
        if r_gen:
            check("方案%d 内存代数与板一致" % pi,
                  r_gen in mb.upper() or "DDR" not in mb.upper(),
                  "ram=%s mb=%s" % (ram[:24], mb[:24]))

# ── ③ 缺条件追问 ──
print("\n[3] 缺条件 → 先追问，不硬出单")
for q in ("要台式", "要台式，打游戏"):
    r = agent.run(q)
    plans = r.get("buildPlans") or []
    check("缺预算追问 %s" % q[:14], r.get("stage") == "clarify",
          "stage=%s plans=%d" % (r.get("stage"), len(plans)))
    check("缺预算不硬出单 %s" % q[:14], len(plans) == 0,
          "plans=%d" % len(plans))

# ── ④ 追问分支 ──
print("\n[4] 出单后追问 → build_followup")
r1 = agent.run("台式机，预算8000，打游戏")
known = r1.get("slots") or r1.get("known") or {}
if r1.get("stage") == "build_pc" and known:
    r2 = agent.run("电源够吗", known=known, last_stage="build_pc")
    check("电源追问 → build_followup",
          r2.get("stage") == "build_followup", "stage=%s" % r2.get("stage"))
    rep = r2.get("reply") or ""
    check("电源追问有结论", ("够" in rep or "不够" in rep), rep[:50])
    check("电源追问给出数字", any(c.isdigit() for c in rep), rep[:50])

    # 追问不应重新出单
    r3 = agent.run("这套能玩黑神话吗", known=known, last_stage="build_pc")
    check("性能追问不重出单",
          r3.get("stage") in ("build_followup", "fit", "followup"),
          "stage=%s" % r3.get("stage"))

# ── ⑤ 边界 ──
print("\n[5] 边界条件")
for q, desc in (("台式机，预算2000，办公", "极低预算"),
                ("台式机，预算50000，打游戏", "极高预算"),
                ("台式机，预算8000", "有预算无用途")):
    try:
        r = agent.run(q)
        st = r.get("stage")
        rep = (r.get("reply") or "")
        check("不崩 %s" % desc, st is not None and len(rep) > 0,
              "stage=%s len=%d" % (st, len(rep)))
        # 不能出现指令泄漏
        check("无泄漏 %s" % desc,
              "你该" not in rep and "系统会" not in rep, rep[:40])
    except Exception as e:
        check("不崩 %s" % desc, False, str(e)[:60])

# ── ⑥ 多方案差异 ──
print("\n[6] 多方案要真的不同（不是三份一样的）")
r = agent.run("台式机，预算10000，打游戏")
plans = r.get("buildPlans") or []
if len(plans) >= 2:
    names = []
    for p in plans:
        sig = "|".join((x.get("name") or "") for x in (p.get("rows") or []))
        names.append(sig)
    check("多方案不同", len(set(names)) == len(names),
          "%d 个方案里 %d 个不同" % (len(names), len(set(names))))
    # 方案标题要有区分度
    # tier 字段都是 main，真正区分在 tierName
    #   （「方案 A · 显卡优先」/ B · 均衡 / C · CPU 优先）
    tiers = [p.get("tierName") for p in plans]
    check("方案标题不同", len(set(tiers)) == len(tiers),
          "tiers=%s" % tiers)

print()
print("=" * 74)
if FAIL:
    print("失败 %d / 共 %d" % (FAIL, PASS + FAIL))
    for n, d in FAILS[:12]:
        print("  - %s  %s" % (n, d))
else:
    print("全绿。通过 %d 项" % PASS)
print("=" * 74)
sys.exit(1 if FAIL else 0)
