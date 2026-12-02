# -*- coding: utf-8 -*-
"""评估新模型 vs 旧模型：用同一批对抗用例对比。

判定口径和 run_adversarial 一致（工具调用/泄漏/数字/链接/伪调用）。
不靠模型措辞打分，只看可验证的事实。
"""
import json
import os
import re
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\电脑涨价分析\tools\agent")
os.chdir(r"E:\电脑涨价分析\tools\agent")

from adversarial_cases import CASES, MULTI_TURNS

LEAK_PAT = re.compile(
    r"判据[:：]|我犯的错|是正确的。|(挑|选)\s*\d+\s*台[:：]|要推荐几台|"
    r"不许自己写|所以回答要|每台写一个|给用户[多角参]|只写机型名|"
    r"程序会自动|下一步[:：]|是用户在提需求")

MUST_NUM = {
    "最便宜的笔记本多少钱": ["1999"],
    "平均价格多少": ["11456"],
    "RTX5060的机器有几台": ["41"],
    "联想有多少台": ["101"],
    "游戏本一共几台": ["117"],
}


def judge(q, r, tools):
    rep = (r.get("reply") or "").strip()
    fails = []
    if not rep:
        fails.append("空")
    if "模型调用失败" in rep:
        fails.append("失败")
    if "我没查清楚" in rep:
        fails.append("兜底")
    if LEAK_PAT.search(rep):
        fails.append("泄漏")
    if q in MUST_NUM and not tools:
        fails.append("没调工具")
    for n in MUST_NUM.get(q, []):
        if n not in rep:
            fails.append("缺%s" % n)
    pairs = re.findall(r"\[([^\]]+)\]\((https?://[^)]+)\)", rep)
    by_url = {}
    for lab, u in pairs:
        core = re.sub(r"[（(][^)）]*[)）]", "", lab).strip()
        by_url.setdefault(u, set()).add(core[:10])
    for u, labs in by_url.items():
        if len(labs) > 1:
            fails.append("串台")
            break
    if re.search(r"(stats|search_models|get_model|show_table|list_parts)\s*\(",
                 rep):
        fails.append("残留调用")
    return (not fails), fails


def run(model_name):
    """用指定模型跑一遍全部用例，返回统计。"""
    import importlib
    import agent_pure as AP
    importlib.reload(AP)
    AP.MODEL = model_name
    AP.build_index()
    try:
        AP.warmup()
    except Exception:
        pass

    ok = bad = 0
    details = []

    for q, kind, _ in CASES:
        try:
            r = AP.answer(q, known={}, history=[],
                          session_id="ev" + str(abs(hash(q)) % 9999))
        except Exception as e:                              # noqa: BLE001
            bad += 1
            details.append((q, kind, ["异常:%s" % str(e)[:20]]))
            continue
        tools = [t["tool"] for t in (r.get("tools_used") or [])]
        passed, fails = judge(q, r, tools)
        if passed:
            ok += 1
        else:
            bad += 1
            details.append((q, kind, fails))

    # 多轮
    for turns, kind, _ in MULTI_TURNS:
        kn, hist = {}, []
        for q in turns:
            try:
                r = AP.answer(q, known=dict(kn), history=list(hist),
                              session_id="evm"
                              + str(abs(hash(turns[0])) % 9999))
            except Exception:                               # noqa: BLE001
                bad += 1
                break
            kn = dict(r.get("known") or {})
            rep = (r.get("reply") or "").strip()
            hist = (hist + [{"role": "user", "content": q},
                            {"role": "assistant", "content": rep[:1200]}])[-16:]
            tools = [t["tool"] for t in (r.get("tools_used") or [])]
            passed, fails = judge(q, r, tools)
            if not passed:
                bad += 1
                details.append((q, kind, fails))
                break
            ok += 1

    return ok, bad, details


def main():
    models = sys.argv[1:] or ["route-v10-q8"]
    print("=" * 84)
    print("模型对比评估 · %d 条用例" % (len(CASES) + len(MULTI_TURNS)))
    print("=" * 84)

    results = {}
    for m in models:
        print()
        print("▶ %s" % m)
        t0 = time.time()
        ok, bad, details = run(m)
        dur = time.time() - t0
        total = ok + bad
        results[m] = (ok, total, details)
        print("  通过 %d / %d = %.1f%%  （%.0fs）"
              % (ok, total, 100.0 * ok / total if total else 0, dur))
        if details:
            print("  失败项：")
            for q, kind, fails in details[:8]:
                print("    %-8s %-30s %s" % (kind, q[:28], "|".join(fails)))

    print()
    print("=" * 84)
    print("汇总")
    for m, (ok, total, _) in results.items():
        print("  %-22s %d/%d = %.1f%%"
              % (m, ok, total, 100.0 * ok / total if total else 0))


if __name__ == "__main__":
    main()
