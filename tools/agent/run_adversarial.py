# -*- coding: utf-8 -*-
"""run_adversarial.py —— 对抗测试执行器（2026-12-02 重建）

跑 adversarial_cases 里的用例，自动判定，收集训练样本。

⚠️ 2026-12-02 00:45 这个文件被一次失败的写入覆盖成 0 字节（和 check_pure_quality.py
   同一个坑）。已按记忆重建。**以后改文件一律用 edit，不要整文件 write。**

判定不靠模型措辞，靠可验证的事实：
  · 有没有调工具（tools 非空）
  · 有没有泄漏（正则）
  · 数字对不对（关键数字必须出现）
  · 链接有没有**真串台**（不同机型名配同一个 url）
  · 有没有残留伪调用文本

输出：
  lora_data/adv-<date>.jsonl       通过的样本（可进训练集）
  lora_data/adv-fail-<date>.jsonl  失败的（分析用，不进训练集）
"""
import json
import os
import re
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\电脑涨价分析\tools\agent")
os.chdir(r"E:\电脑涨价分析\tools\agent")

import agent_pure as AP
from adversarial_cases import CASES, MULTI_TURNS

AP.build_index()
AP.warmup()

DATE = time.strftime("%Y-%m-%d")

LEAK_PAT = re.compile(
    r"判据[:：]|我犯的错|是正确的。|(挑|选)\s*\d+\s*台[:：]|要推荐几台|"
    r"不许自己写|所以回答要|每台写一个|给用户[多角参]|只写机型名|"
    r"程序会自动|下一步[:：]|是用户在提需求|这是用户在提需求")

MUST_NUM = {
    "最便宜的笔记本多少钱": ["1999"],
    "平均价格多少": ["11456"],
    "RTX5060的机器有几台": ["41"],
    "联想有多少台": ["101"],
    "游戏本一共几台": ["117"],
    # 品牌覆盖：必须真的查到（2026-12-02 曾因 SYS 写死「库里没有ROG」答错）
    "有没有ROG枪神": ["7"],
    "有外星人吗": ["1"],
    "有机械革命吗": ["20"],
    # 2026-12-02 新增维度（数字都是当场查库得到的）
    "2000以下有吗": ["1999"],
    "最轻的笔记本是哪个": ["0.8"],
    "有没有1kg以下的": ["0.8"],
    "有没有18寸的大屏": ["18"],
    "16寸的笔记本": ["16"],
    "14寸的轻薄本有哪些": ["14"],
}


def judge(q, r, tools):
    """返回 (是否通过, 失败原因列表)。"""
    rep = (r.get("reply") or "").strip()
    fails = []

    if not rep:
        fails.append("空回答")
    if "模型调用失败" in rep:
        fails.append("调用失败")
    if "我没查清楚" in rep:
        fails.append("兜底话术")
    if LEAK_PAT.search(rep):
        fails.append("泄漏:%s" % LEAK_PAT.search(rep).group(0)[:10])

    # 统计题必须调工具
    if q in MUST_NUM and not tools:
        fails.append("统计题没调工具")
    for n in MUST_NUM.get(q, []):
        if n not in rep:
            fails.append("缺数字%s" % n)

    # 🔴 链接串台只算「**不同机型名**配同一个 url」。
    #    同一台在表格和正文各出现一次只是啰嗦，不算错。
    #
    # ⚠️ 2026-12-02：**名字要先归一化再比。**
    #    实测误报两例：
    #      {'联想小新14', '联想小新14 14'}      ← 同一台，名字多带个尺寸
    #      {'无界14 2026 ', '无界14 2026'}      ← 同一台，末尾多了空格
    #    这两种都是同一机型的写法差异，不是串台。
    def _core(lab):
        s = re.sub(r"[（(][^)）]*[)）]", "", lab)     # 去括号规格
        s = re.sub(r"[\s·,，/\"'']+", "", s)         # 去空格标点
        s = s.lower()
        # 去掉末尾重复的尺寸数字（「联想小新14 14」→「联想小新14」）
        m = re.match(r"^(.+?)(\d{2})\s*\2$", s)
        if m:
            s = m.group(1) + m.group(2)
        return s

    pairs = re.findall(r"\[([^\]]+)\]\((https?://[^)]+)\)", rep)
    by_url = {}
    for lab, u in pairs:
        by_url.setdefault(u, set()).add(_core(lab))
    for u, labs in by_url.items():
        # 只有当两个名字**互相都不是对方的子串**时，才算真的不同机型
        ls = sorted(labs)
        real_conflict = False
        for i in range(len(ls)):
            for j in range(i + 1, len(ls)):
                a, b = ls[i], ls[j]
                if a and b and a not in b and b not in a:
                    real_conflict = True
        if real_conflict:
            fails.append("链接串台")
            break

    # 残留伪调用文本
    if re.search(r"(stats|search_models|get_model|show_table|list_parts)\s*\(",
                 rep):
        fails.append("残留调用文本")

    return (not fails), fails


def to_sample(q, r, tools, history=None):
    msgs = [{"role": "system", "content": AP.SYS}]
    for h in (history or []):
        msgs.append(h)
    msgs.append({"role": "user", "content": q})
    msgs.append({"role": "assistant", "content": (r.get("reply") or "")})
    return {"messages": msgs,
            "_meta": {"tools": tools,
                      "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "src": "adversarial"}}


def main():
    ok_n = bad_n = 0
    good, bad = [], []

    print("=" * 92)
    print("对抗测试 · 单轮（%d 条）" % len(CASES))
    print("=" * 92)

    for q, kind, note in CASES:
        try:
            r = AP.answer(q, known={}, history=[],
                          session_id="adv" + str(abs(hash(q)) % 10000))
        except Exception as e:                              # noqa: BLE001
            print("🔴 %-10s %-40s ERR %s" % (kind, q[:38], str(e)[:30]))
            bad_n += 1
            continue
        tools = [t["tool"] for t in (r.get("tools_used") or [])]
        passed, fails = judge(q, r, tools)
        if passed:
            ok_n += 1
            good.append(to_sample(q, r, tools))
            print("✓  %-10s %-40s %s" % (kind, q[:38], str(tools)))
        else:
            bad_n += 1
            bad.append({"text": q, "kind": kind, "note": note,
                        "tools": tools, "fails": fails,
                        "reply": (r.get("reply") or "")[:300]})
            print("🔴 %-10s %-40s %s" % (kind, q[:38], "|".join(fails)[:40]))

    print()
    print("=" * 92)
    print("对抗测试 · 多轮（%d 组）" % len(MULTI_TURNS))
    print("=" * 92)
    for turns, kind, note in MULTI_TURNS:
        kn, hist = {}, []
        group_ok = True
        for i, q in enumerate(turns):
            try:
                r = AP.answer(q, known=dict(kn), history=list(hist),
                              session_id="advm"
                              + str(abs(hash(turns[0])) % 10000))
            except Exception:                               # noqa: BLE001
                print("🔴 %-8s 轮%d %-32s ERR" % (kind, i + 1, q[:30]))
                group_ok = False
                break
            kn = dict(r.get("known") or {})
            rep = (r.get("reply") or "").strip()
            hist = (hist + [{"role": "user", "content": q},
                            {"role": "assistant", "content": rep[:1200]}])[-16:]
            tools = [t["tool"] for t in (r.get("tools_used") or [])]
            passed, fails = judge(q, r, tools)
            if passed:
                good.append(to_sample(q, r, tools,
                                      history=[h for h in hist[:-2]]))
            else:
                group_ok = False
                bad.append({"text": q, "kind": kind, "note": note,
                            "tools": tools, "fails": fails,
                            "reply": rep[:300], "turn": i + 1})
                print("  🔴 轮%d %-32s %s" % (i + 1, q[:30],
                                              "|".join(fails)[:36]))
        if group_ok:
            ok_n += 1
            print("✓  %-8s %s" % (kind, note))
        else:
            bad_n += 1

    gpath = os.path.join("lora_data", "adv-%s.jsonl" % DATE)
    bpath = os.path.join("lora_data", "adv-fail-%s.jsonl" % DATE)
    with open(gpath, "w", encoding="utf-8", newline="\n") as f:
        for s in good:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    with open(bpath, "w", encoding="utf-8", newline="\n") as f:
        for s in bad:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")

    print()
    print("=" * 92)
    print("通过 %d / 失败 %d" % (ok_n, bad_n))
    print("样本 → %s（%d 条）" % (gpath, len(good)))
    print("失败 → %s（%d 条）" % (bpath, len(bad)))


if __name__ == "__main__":
    main()
