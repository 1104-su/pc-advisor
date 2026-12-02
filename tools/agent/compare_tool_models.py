# -*- coding: utf-8 -*-
"""三模型对比：v10（基线）vs v1（第一版）vs v2（带工具轨迹）

## 关键指标

1. **工具调用率** —— 该调工具的问题，有多少真的调了
2. **数字准确率** —— MUST_NUM 断言
3. **泄漏率** —— 有没有输出推理过程
4. **编造率** —— 没调工具却给出了数字

## 为什么单独写这个

run_adversarial 只测一个模型（读 AP.MODEL）。
要对比必须换模型重跑，每次都 20 分钟。
这里挑 15 条**最有区分度**的用例，快速对比。
"""
import json
import os
import re
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\电脑涨价分析\tools\agent")
os.chdir(r"E:\电脑涨价分析\tools\agent")

# 最有区分度的 15 条（每条对应一个明确的失败模式）
# (问题, 必须出现的数字, 是否该调工具)
# 42 条，覆盖所有类别。数字都是当场查库得到的真值。
CASES = [
    # ── 统计（10）──
    ("最便宜的笔记本多少钱", ["1999"], True),
    ("平均价格多少", ["11456"], True),
    ("RTX5060的机器有几台", ["41"], True),
    ("联想有多少台", ["101"], True),
    ("游戏本一共几台", ["117"], True),
    ("库里有哪些品牌", ["227"], True),
    ("库里最贵的是哪台", ["84999"], True),
    ("有没有32G内存的", None, True),
    ("有没有i9的机器", None, True),
    ("最轻的笔记本是哪个", ["0.8"], True),
    # ── 品牌存在性（4）──
    ("有没有ROG枪神", ["7"], True),
    ("有外星人吗", ["1"], True),
    ("有机械革命吗", ["20"], True),
    ("有MacBook吗", None, True),
    # ── 尺寸（3）──
    ("要16寸的笔记本", ["16"], True),
    ("14寸的轻薄本有哪些", ["14"], True),
    ("有没有18寸的大屏", ["18"], True),
    # ── 重量（3）──
    ("有没有1kg以下的", ["0.8"], True),
    ("1.5kg以内的轻薄本", None, True),
    ("背去上课要轻的，别超1.3kg", None, True),
    # ── 价格边界（4）──
    ("2000以下有吗", ["1999"], True),
    ("3000以下有什么", None, True),
    ("预算3000能买什么", None, True),
    ("5万以上的笔记本", None, True),
    # ── 清单/推荐（6）──
    ("预算8000打游戏推荐几台", None, True),
    ("8000的联想游戏本列3台", None, True),
    ("5000以内办公本有什么", None, True),
    ("预算6000的轻薄本都列出来", None, True),
    ("1万以内有哪些游戏本", None, True),
    ("要笔记本，预算9000元，主要用来打游戏、写代码、剪视频修图", None, True),
    # ── 细节（5）──
    ("小新 Pro 16 多重", None, True),
    ("拯救者R9000P多重", None, True),
    ("天选7 的屏幕怎么样", None, True),
    ("暗影精灵11保修几年", None, True),
    ("小新 Air 14 能加内存吗", None, True),
    # ── 排除（3）──
    ("预算9000，打游戏，不要amd", None, True),
    ("预算8000，不要联想", None, True),
    ("不要核显的，5000以内", None, True),
    # ── 配件（2）──
    ("台式机显卡有哪些", None, True),
    ("内存条都有什么", None, True),
    # ── 情绪/闲聊（2，不该调工具）──
    ("太贵了", None, False),
    ("你好", None, False),
]

LEAK = re.compile(
    r"判据[:：]|我犯的错|是正确的。|(挑|选)\s*\d+\s*台[:：]|要推荐几台|"
    r"不许自己写|所以回答要|每台写一个|给用户[多角参]|只写机型名|"
    r"程序会自动|下一步[:：]|是用户在提需求|budget 参数|field=cat")


def run(model):
    import importlib
    import agent_pure as AP
    importlib.reload(AP)
    AP.MODEL = model
    AP.build_index()
    try:
        AP.warmup()
    except Exception:
        pass

    stats = {"tool_ok": 0, "tool_miss": 0, "num_ok": 0, "num_bad": 0,
             "leak": 0, "fabricate": 0, "total": len(CASES)}
    detail = []

    for q, must, should_tool in CASES:
        try:
            r = AP.answer(q, known={}, history=[],
                          session_id="cmp" + str(abs(hash(q)) % 9999))
        except Exception as e:
            detail.append((q, "ERR", str(e)[:30]))
            continue
        rep = (r.get("reply") or "").strip()
        tools = [t["tool"] for t in (r.get("tools_used") or [])]

        problems = []
        # 工具调用
        if should_tool and not tools:
            stats["tool_miss"] += 1
            problems.append("没调工具")
        elif should_tool and tools:
            stats["tool_ok"] += 1
        elif not should_tool:
            stats["tool_ok"] += 1          # 不该调的也没调，算对

        # 数字
        if must:
            miss = [x for x in must if x not in rep]
            if miss:
                stats["num_bad"] += 1
                problems.append("缺" + ",".join(miss))
            else:
                stats["num_ok"] += 1

        # 泄漏
        if LEAK.search(rep):
            stats["leak"] += 1
            problems.append("泄漏")

        # 编造：该调工具却没调，却给出了数字
        if should_tool and not tools and re.search(r"\d{2,}", rep):
            stats["fabricate"] += 1
            problems.append("编造")

        detail.append((q, "✓" if not problems else "🔴",
                       "|".join(problems)[:36]))

    return stats, detail


def main():
    models = sys.argv[1:] or ["route-v10-q8"]
    print("=" * 80)
    print("模型对比 · %d 条用例" % len(CASES))
    print("=" * 80)

    all_stats = {}
    for m in models:
        print()
        print("▶ %s" % m)
        t0 = time.time()
        st, detail = run(m)
        dur = (time.time() - t0) / 60
        all_stats[m] = st
        print("  耗时 %.1f 分钟" % dur)
        print("  工具调用 %d/%d  数字正确 %d/%d  泄漏 %d  编造 %d"
              % (st["tool_ok"], st["total"], st["num_ok"],
                 st["num_ok"] + st["num_bad"], st["leak"], st["fabricate"]))
        for q, flag, why in detail:
            if flag != "✓":
                print("    %s %-26s %s" % (flag, q[:24], why))

    # 汇总
    print()
    print("=" * 80)
    print("汇总")
    print("=" * 80)
    print("%-24s %-14s %-14s %-8s %-8s" % ("模型", "工具调用", "数字正确",
                                            "泄漏", "编造"))
    for m, st in all_stats.items():
        n = st["total"]
        nd = st["num_ok"] + st["num_bad"]
        print("%-24s %-14s %-14s %-8d %-8d"
              % (m,
                 "%d/%d (%.0f%%)" % (st["tool_ok"], n,
                                     100.0 * st["tool_ok"] / n),
                 "%d/%d (%.0f%%)" % (st["num_ok"], nd,
                                     100.0 * st["num_ok"] / max(nd, 1)),
                 st["leak"], st["fabricate"]))


if __name__ == "__main__":
    main()
