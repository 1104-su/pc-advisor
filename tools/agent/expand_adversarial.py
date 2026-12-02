# -*- coding: utf-8 -*-
"""扩充对抗训练集：同一条用例跑多遍，收集不同的正确回答。

## 为什么

训练数据里对抗样本只有 40 条带工具记录，而 real-log 有 550 条。
比例失衡 → 模型学到的主要是旧架构的行为。

## 做法

1. 66 条单轮用例 × N 遍
2. 9 组多轮场景 × N 遍
3. 每遍用不同的 session_id（避免历史污染）
4. 只用判定通过的样本
5. 追加到 adv-YYYY-MM-DD.jsonl

## 用法

```powershell
# 跑 2 遍（约 30 分钟）
python expand_adversarial.py --rounds 2

# 跑 3 遍（约 45 分钟）
python expand_adversarial.py --rounds 3
```
"""
import argparse
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\电脑涨价分析\tools\agent")
os.chdir(r"E:\电脑涨价分析\tools\agent")

from adversarial_cases import CASES, MULTI_TURNS
import run_adversarial as RA


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    import agent_pure as AP
    AP.build_index()
    try:
        AP.warmup()
    except Exception:
        pass

    out = args.out or os.path.join(
        "lora_data", "adv-%s.jsonl" % time.strftime("%Y-%m-%d"))
    # 先读已有的，避免重复
    existing = set()
    if os.path.exists(out):
        for ln in open(out, encoding="utf-8"):
            if ln.strip():
                try:
                    s = json.loads(ln)
                    for m in s.get("messages") or []:
                        if m.get("role") == "user":
                            existing.add(m.get("content") or "")
                            break
                except Exception:
                    pass
    print("已有 %d 条样本（按 user 内容去重）" % len(existing))
    print("计划跑 %d 遍 × %d 条单轮 + %d 组多轮"
          % (args.rounds, len(CASES), len(MULTI_TURNS)))
    print()

    good, bad = [], 0
    t0 = time.time()

    for rnd in range(args.rounds):
        print("=" * 70)
        print("第 %d / %d 遍" % (rnd + 1, args.rounds))
        print("=" * 70)

        for i, (q, kind, note) in enumerate(CASES, 1):
            # 已收集过就跳过（省时间）
            if q in existing:
                continue
            try:
                r = AP.answer(q, known={}, history=[],
                              session_id="exp%d_%d_%d"
                              % (rnd, i, abs(hash(q)) % 9999))
            except Exception as e:
                bad += 1
                continue
            tools = [t["tool"] for t in (r.get("tools_used") or [])]
            passed, fails = RA.judge(q, r, tools)
            if passed:
                good.append(RA.to_sample(q, r, tools))
                existing.add(q)
                print("  ✓ %-10s %-38s %s" % (kind, q[:36], str(tools)[:22]))
            else:
                bad += 1
                print("  🔴 %-10s %-38s %s" % (kind, q[:36],
                                               "|".join(fails)[:28]))

        # 多轮
        for turns, kind, note in MULTI_TURNS:
            key = turns[0]
            if key in existing:
                continue
            kn, hist, ok = {}, [], True
            for j, q in enumerate(turns):
                try:
                    r = AP.answer(q, known=dict(kn), history=list(hist),
                                  session_id="expm%d_%d_%d"
                                  % (rnd, j, abs(hash(turns[0])) % 9999))
                except Exception:
                    ok = False
                    break
                kn = dict(r.get("known") or {})
                rep = (r.get("reply") or "").strip()
                hist = (hist + [{"role": "user", "content": q},
                                {"role": "assistant",
                                 "content": rep[:1200]}])[-16:]
                tools = [t["tool"] for t in (r.get("tools_used") or [])]
                passed, fails = RA.judge(q, r, tools)
                if not passed:
                    ok = False
                    break
                good.append(RA.to_sample(q, r, tools,
                                         history=[h for h in hist[:-2]]))
            if ok:
                existing.add(key)
                print("  ✓ %-8s %s" % (kind, note[:40]))
            else:
                bad += 1

    # 追加写
    if good:
        with open(out, "a", encoding="utf-8", newline="\n") as f:
            for s in good:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")

    dur = (time.time() - t0) / 60
    print()
    print("=" * 70)
    print("完成：新增 %d 条 / 失败 %d 条 / 耗时 %.1f 分钟"
          % (len(good), bad, dur))
    print("输出：%s" % out)
    total = sum(1 for ln in open(out, encoding="utf-8") if ln.strip())
    print("文件总条数：%d" % total)


if __name__ == "__main__":
    main()
