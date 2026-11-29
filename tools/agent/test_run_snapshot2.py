# -*- coding: utf-8 -*-
"""expand_snapshot.py —— 扩充 _run 快照：覆盖分支入口 + 记录分支命中

## 为什么

现有 35 条只覆盖 7 个 stage，对 48 个顶层分支来说太少。
要拆 `_run`，得先能**看出**拆分后哪个分支的行为变了。

## 两个改进

① **加分支标记**：记录这轮走了哪个顶层分支
   做法：在 _run 里插一个轻量探针（只记录，不改逻辑）

② **扩输入**：针对每个分支的入口条件各造 2-3 条

## 探针怎么加才安全

不能改 _run 的逻辑。做法：
  · 模块级加 `_BRANCH = [None]` 记录当前分支
  · 在每个顶层 if 的 body 首行插入 `_BRANCH[0] = "分支名"`
  · 这行是纯赋值，不影响控制流

⚠️ 但自动插入 48 处风险高。先做**低侵入**版本：
   只记录 stage + 关键槽位，靠输入多样性覆盖分支。
"""
import ast
import io
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

AG = r"E:\电脑涨价分析\tools\agent"
sys.path.insert(0, AG)
os.chdir(AG)

import agent
import core

SNAP = os.path.join(AG, "_snapshot_run2.json")

# 针对每个分支入口条件造输入
CASES = [
    # ── 0a 空/无实义 ──
    ("", {}),
    ("   ", {}),
    ("哈哈哈", {}),
    ("嗯", {}),
    ("。。。", {}),
    # ── 0a1 社交 ──
    ("你好", {}),
    ("谢谢你", {}),
    ("太贵了", {}),
    ("好的知道了", {}),
    ("行吧", {}),
    ("不要了", {}),
    # ── 0b 范围外（手机/家电等）──
    ("推荐个手机", {}),
    ("洗衣机哪个好", {}),
    # ── 0b2 analyze ──
    ("库里最便宜的是哪台", {}),
    ("有多少台带独显", {}),
    ("五千以下有几台", {}),
    ("各品牌分布", {}),
    ("平均价格多少", {}),
    ("哪个牌子机型最多", {}),
    # ── 0b3 ghost（不存在的机型）──
    ("小米SU7怎么样", {}),
    ("华为Mate70好不好", {}),
    # ── 0c 点名机型 ──
    ("拯救者Y9000P怎么样", {}),
    ("小新16如何", {}),
    ("天选6 Pro多少钱", {}),
    # ── 0d 品类+预算 ──
    ("想买个笔记本", {}),
    ("要笔记本，预算7000", {}),
    ("要台式", {}),
    ("预算5000", {}),
    ("笔记本", {}),
    # ── 0e 装机 ──
    ("台式机，预算8000，打游戏", {}),
    ("装一台，预算一万，跑模型", {}),
    ("配个5000的电脑，办公", {}),
    ("组装一台剪辑用的，预算12000", {}),
    # ── 0f 推荐 ──
    ("要笔记本，预算7000，打游戏", {}),
    ("要笔记本，预算5000，办公用", {}),
    ("要笔记本，预算8000，学设计", {}),
    ("要笔记本，预算10000，剪视频", {}),
    ("笔记本，预算15000，跑模型", {}),
    ("轻薄本，预算6000，写代码", {}),
    ("游戏本，预算9000", {}),
    # ── 0g 配件/升级 ──
    ("加条内存", {}),
    ("换个固态", {}),
    ("内存条多少钱", {}),
    ("固态推荐一个", {}),
    # ── 多轮：带 known ──
    ("换一台", {"known": {"cat": "thin", "budget": 7000,
                          "purpose": ["gaming"]}}),
    ("太贵了", {"known": {"cat": "thin", "budget": 8000,
                          "purpose": ["gaming"]}}),
    ("内存要32G", {"known": {"cat": "thin", "budget": 8000}}),
    ("其实我主要办公", {"known": {"cat": "thin", "budget": 8000,
                                "purpose": ["gaming"]}}),
    ("有没有便宜点的", {"known": {"cat": "thin", "budget": 8000}}),
    ("不要联想的", {"known": {"cat": "thin", "budget": 8000}}),
    ("那华硕呢", {"known": {"cat": "thin", "budget": 8000}}),
    ("还有吗", {"known": {"cat": "thin", "budget": 8000}}),
    ("全部列出来", {"known": {"cat": "thin", "budget": 8000}}),
    ("预算降到6000", {"known": {"cat": "thin", "budget": 8000}}),
    ("预算提高到12000", {"known": {"cat": "thin", "budget": 8000}}),
    # ── 多轮：带 focus ──
    ("这个能玩黑神话吗", {"focus": "thin-xiaoxin16"}),
    ("电池能用多久", {"focus": "thin-xiaoxin16"}),
    ("保修几年", {"focus": "thin-xiaoxin16"}),
    ("屏幕怎么样", {"focus": "thin-xiaoxin16"}),
    ("有什么缺点", {"focus": "thin-xiaoxin16"}),
    ("值不值", {"focus": "thin-xiaoxin16"}),
    ("就是这台", {"focus": "thin-xiaoxin16"}),
    ("换个颜色", {"focus": "thin-xiaoxin16"}),
    # ── 装机追问（known 用下面 _build_known() 动态构造）──
    ("电源够吗", {"__build__": True}),
    ("这套能玩黑神话吗", {"__build__": True}),
    ("固态换成1T", {"__build__": True}),
    # ── 换一台但池子翻完（exhausted）──
    ("换一台", {"__seen_all__": True}),

    # ── 异常 ──
    ("？？？", {}),
    ("asdfgh", {}),
    ("买电脑", {}),
    ("你们是什么", {}),
]


def sig(r):
    kn = r.get("known") or r.get("slots") or {}
    return {
        "stage": r.get("stage"),
        "cat": kn.get("cat"),
        "budget": kn.get("budget"),
        "purpose": sorted(kn.get("purpose") or []),
        "carry": kn.get("carry"),
        "years": kn.get("years"),
        "dormWatt": kn.get("dormWatt"),
        "focus": r.get("focus"),
        "n_q": len(r.get("questions") or []),
        "n_w": len(r.get("warnings") or []),
        "n_ranked": len((r.get("kernel") or {}).get("ranked")
                        or r.get("ranked") or []),
        "n_plans": len(r.get("buildPlans") or []),
    }


_BUILD_KNOWN = [None]


def _build_known():
    """真实出一单，拿它的 slots。
    装机追问需要 _build 字段，手写的 known 没有。"""
    if _BUILD_KNOWN[0] is None:
        r = agent.run("台式机，预算8000，打游戏")
        _BUILD_KNOWN[0] = r.get("slots") or r.get("known") or {}
    return _BUILD_KNOWN[0]


def run_all():
    out = []
    for i, (text, kw) in enumerate(CASES, 1):
        try:
            if kw.get("__build__"):
                kw = {"known": _build_known(), "last_stage": "build_pc"}
            if kw.get("__seen_all__"):
                # 把池子里该条件下的所有候选都记为「已看过」
                _kn = {"cat": "thin", "budget": 5000}
                _ids = [o["id"] for o in core.pool_offers()
                        if o.get("cat") == "thin"
                        and (o.get("price") or 0) <= 5000 * 1.05]
                kw = {"known": _kn, "seen": _ids or ["x"]}
            r = agent.run(text, **kw)
            out.append({"input": text, "kw_k": sorted(str(k) for k in kw),
                        "sig": sig(r)})
        except Exception as e:
            out.append({"input": text, "kw_k": sorted(kw.keys()),
                        "sig": {"error": type(e).__name__}})
        if i % 20 == 0:
            print("  %d/%d" % (i, len(CASES)))
    return out


def main():
    save = "--save" in sys.argv
    print("运行 %d 个输入…" % len(CASES))
    now = run_all()

    if save:
        io.open(SNAP, "w", encoding="utf-8", newline="\n").write(
            json.dumps(now, ensure_ascii=False, indent=1))
        from collections import Counter
        c = Counter(x["sig"].get("stage") for x in now)
        print()
        print("✓ 基线 %s（%d 条）" % (os.path.basename(SNAP), len(now)))
        print("  stage 分布:")
        for k, v in c.most_common():
            print("    %-16s %d" % (str(k), v))
        # 检查有没有跑出 None stage（说明分支没覆盖到）
        none_n = sum(1 for x in now if not x["sig"].get("stage"))
        print("  stage 为空: %d %s" % (none_n, "✓" if not none_n else "🔴"))
        return 0

    if not os.path.exists(SNAP):
        print("✗ 没基线，先 --save")
        return 1
    base = json.load(io.open(SNAP, encoding="utf-8"))
    if len(base) != len(now):
        print("✗ 用例数变了：%d vs %d" % (len(base), len(now)))
        return 1
    diffs = [(b, n) for b, n in zip(base, now) if b["sig"] != n["sig"]]
    print()
    if diffs:
        print("🔴 行为变了 %d / %d" % (len(diffs), len(now)))
        for b, n in diffs[:15]:
            print()
            print("  输入: %r" % b["input"][:40])
            for k in b["sig"]:
                if b["sig"].get(k) != n["sig"].get(k):
                    print("    %-14s %r → %r"
                          % (k, b["sig"].get(k), n["sig"].get(k)))
        return 1
    print("✓ 全部一致（%d 条）" % len(now))
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
