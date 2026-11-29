# -*- coding: utf-8 -*-
"""test_run_snapshot.py —— `_run` 行为快照测试（拆分的安全网）

## 为什么需要

`agent._run` 有 1697 行、48 个顶层 if 分支，是本项目最大的技术债。
但**没有任何测试能保证拆分不改变行为** —— 现有的 test_* 都是针对性断言，
覆盖不到"所有输入下 _run 的行为".

要拆这个函数，先要有这张网：记录大量输入下的输出指纹，
改动后逐条比对，任何差异都能抓到。

## 快照什么

对每个输入，记录：
    stage / slots 关键字段 / focus / questions 数量
    / reply 长度 / reply 前 40 字 / warnings 数量

**不记录 reply 全文** —— 模型输出有随机性，
但 stage + slots + focus 这些结构性结果是确定的。

## 怎么用

    python test_run_snapshot.py --save     # 生成基线（首次或确认变更后）
    python test_run_snapshot.py            # 比对（拆代码后跑）

⚠️ 这个测试要调模型，慢（每条约 0.5-1 秒）。
   所以单独一个文件，不进常规回归。
"""
import io
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

AG = r"E:\电脑涨价分析\tools\agent"
sys.path.insert(0, AG)
os.chdir(AG)

import agent

SNAP = os.path.join(AG, "_snapshot_run.json")

# 覆盖所有 stage 分支 + 关键边界
CASES = [
    # ① 早退分支
    ("", {}),
    ("   ", {}),
    ("哈哈哈", {}),
    ("谢谢", {}),
    ("太贵了", {}),
    ("好的", {}),
    # ② 统计 / 分析
    ("库里最便宜的是哪台", {}),
    ("有多少台带独显", {}),
    ("五千以下有几台", {}),
    ("各品牌分布", {}),
    # ③ 品类 + 预算
    ("想买个笔记本", {}),
    ("要笔记本，预算7000", {}),
    ("要台式", {}),
    ("台式机，预算8000，打游戏", {}),
    ("台式机，预算6000，办公", {}),
    ("装一台，预算一万，跑模型", {}),
    # ④ 完整推荐
    ("要笔记本，预算7000，打游戏", {}),
    ("要笔记本，预算5000，办公用", {}),
    ("要笔记本，预算8000，学设计", {}),
    ("要笔记本，预算10000，剪视频", {}),
    ("笔记本，预算15000，跑模型", {}),
    # ⑤ 配件 / 升级
    ("加条内存", {}),
    ("换个固态", {}),
    ("内存条多少钱", {}),
    # ⑥ 多轮（带 known）
    ("换一台", {"known": {"cat": "thin", "budget": 7000,
                          "purpose": ["gaming"]}}),
    ("太贵了", {"known": {"cat": "thin", "budget": 8000,
                          "purpose": ["gaming"]}}),
    ("内存要32G", {"known": {"cat": "thin", "budget": 8000}}),
    ("其实我主要办公", {"known": {"cat": "thin", "budget": 8000,
                                "purpose": ["gaming"]}}),
    # ⑦ 带 focus
    ("这个能玩黑神话吗", {"focus": "thin-xiaoxin16"}),
    ("电池能用多久", {"focus": "thin-xiaoxin16"}),
    ("保修几年", {"focus": "thin-xiaoxin16"}),
    # ⑧ 装机追问
    ("电源够吗", {"known": {"cat": "desktop", "budget": 8000,
                            "purpose": ["gaming"]},
                  "last_stage": "build_pc"}),
    # ⑨ 异常输入
    ("？？？", {}),
    ("asdfgh", {}),
    ("买电脑", {}),
]


def sig(r):
    """提取行为指纹（不含回复全文，避免模型随机性）"""
    kn = r.get("known") or r.get("slots") or {}
    rep = r.get("reply") or ""
    return {
        "stage": r.get("stage"),
        "cat": kn.get("cat"),
        "budget": kn.get("budget"),
        "purpose": sorted(kn.get("purpose") or []),
        "carry": kn.get("carry"),
        "focus": r.get("focus"),
        "n_questions": len(r.get("questions") or []),
        "n_warnings": len(r.get("warnings") or []),
        "n_ranked": len((r.get("kernel") or {}).get("ranked")
                        or r.get("ranked") or []),
        "n_plans": len(r.get("buildPlans") or []),
        # ⚠️ 不记 reply 长度：模型措辞每次都不同（实测 200→150 波动）。
        #    要盯的是**结构性行为**：stage / 槽位 / focus / 候选数量。
    }


def run_all():
    out = []
    for i, (text, kw) in enumerate(CASES, 1):
        try:
            r = agent.run(text, **kw)
            out.append({"input": text, "kw": kw, "sig": sig(r)})
        except Exception as e:
            out.append({"input": text, "kw": kw,
                        "sig": {"error": type(e).__name__}})
        if i % 10 == 0:
            print("  %d/%d" % (i, len(CASES)))
    return out


def main():
    save = "--save" in sys.argv
    print("运行 %d 个输入…" % len(CASES))
    now = run_all()

    if save:
        io.open(SNAP, "w", encoding="utf-8", newline="\n").write(
            json.dumps(now, ensure_ascii=False, indent=1))
        print()
        print("✓ 基线已保存 %s（%d 条）" % (os.path.basename(SNAP), len(now)))
        from collections import Counter
        c = Counter(x["sig"].get("stage") for x in now)
        print("  stage 分布: %s" % dict(c))
        return 0

    if not os.path.exists(SNAP):
        print("✗ 没有基线，先跑 --save")
        return 1

    base = json.load(io.open(SNAP, encoding="utf-8"))
    if len(base) != len(now):
        print("✗ 用例数变了：基线 %d，现在 %d" % (len(base), len(now)))
        return 1

    diffs = []
    for b, n in zip(base, now):
        if b["sig"] != n["sig"]:
            diffs.append((b, n))

    print()
    print("=" * 74)
    if diffs:
        print("🔴 行为变了 %d / %d 条" % (len(diffs), len(now)))
        print("=" * 74)
        for b, n in diffs[:15]:
            print()
            print("  输入: %r" % b["input"][:40])
            bs, ns = b["sig"], n["sig"]
            for k in bs:
                if bs.get(k) != ns.get(k):
                    print("    %-18s %r → %r" % (k, bs.get(k), ns.get(k)))
        return 1
    else:
        print("✓ 全部一致（%d 条）" % len(now))
        print("=" * 74)
        return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
