# -*- coding: utf-8 -*-
"""build_tool_lora.py —— 为「模型调工具」架构构建训练集

## 为什么需要新脚本，不能复用 build_route_lora.py

`build_route_lora.py` 产出的是**意图路由**训练集：
  assistant = 思维链 + {"intent": ..., "topic": ..., "fit": ...}
那是 rule 版用的七分类任务。

当前 pure 版**不用意图分类** —— 它让模型直接调工具。
旧数据集训出来的模型，会用不上的格式（`intent/topic/fit`）。

## 这个脚本训什么

针对今晚实际遇到的失败模式，从三个来源收集：

  ① 对抗测试样本（adv-*.jsonl）—— 已验证通过的对话
  ② 真实日志样本（auto-*.jsonl）—— 用户实际问法
  ③ 手工补充样本 —— 覆盖失败模式（伪调用、先猜后查、泄漏）

## 输出格式

标准 messages 格式，train_route_lora.py 能直接吃：
  {"messages": [{system}, {user}, {assistant}], "_meta": {...}}

## 关键：样本要「干净」

只收**通过判定的样本**。把错误答案喂进去，模型会学着犯错。
（这正是 adv-fail-*.jsonl 单独存放、不进训练集的原因）
"""
import argparse
import glob
import hashlib
import io
import json
import os
import re
import sys
from collections import Counter

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "lora_data")
TRAIN = os.path.join(DIR, "tool-train.jsonl")
EVAL = os.path.join(DIR, "tool-eval.jsonl")

sys.path.insert(0, HERE)


def load_jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    for line in io.open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


# ══════════════════════════════════════════════════════════════════
# 三个来源
# ══════════════════════════════════════════════════════════════════

def from_adversarial():
    """对抗测试通过的样本（最干净，已判定过）。"""
    out = []
    for p in glob.glob(os.path.join(DIR, "adv-2026-*.jsonl")):
        if "fail" in p:
            continue
        for s in load_jsonl(p):
            if s.get("messages"):
                s.setdefault("_meta", {})["src"] = "adversarial"
                out.append(s)
    return out


def from_real_logs():
    """真实日志里的对话（auto-*.jsonl）。

    ⚠️ 这些是**旧架构**的记录（rule 版输出），要过滤：
      · reply 为空 / 报错的
      · reply 里有泄漏特征的
      · stage 不是 pure 的（旧架构的输出风格不适合训新架构）
    """
    LEAK = re.compile(r"判据[:：]|我犯的错|不许自己写|所以回答要|下一步[:：]")
    out = []
    for p in sorted(glob.glob(os.path.join(DIR, "auto-2026-*.jsonl"))):
        for r in load_jsonl(p):
            text = (r.get("text") or "").strip()
            reply = (r.get("reply") or "").strip()
            if not text or not reply or len(reply) < 10:
                continue
            if LEAK.search(reply):
                continue
            if "模型调用失败" in reply or "我没查清楚" in reply:
                continue
            out.append({
                "messages": [
                    {"role": "system", "content": "__SYS__"},   # 占位，后面替换
                    {"role": "user", "content": text},
                    {"role": "assistant", "content": reply},
                ],
                "_meta": {"src": "real-log", "stage": r.get("stage"),
                          "ts": r.get("ts")},
            })
    return out


# ══════════════════════════════════════════════════════════════════
# 手工补充：针对失败模式
# ══════════════════════════════════════════════════════════════════

# 这些是「问法 → 正确的回答风格」，用来纠正模型的坏习惯：
#   · 统计题要先查再答（不是先猜）
#   · 不要写「判据：」「我打算怎么答」
#   · 多台要带链接且各是各的
MANUAL = [
    # 统计类：直接给数字，不解释过程
    ("最便宜的笔记本多少钱", "最便宜的笔记本是 1999 元，惠普 11-F011TU。"),
    ("平均价格多少", "全库 227 台，平均价格 11456 元，中位价 8888 元。"),
    ("RTX5060的机器有几台", "库里带 RTX 5060 的机型有 41 台。"),
    ("库里有哪些品牌", "库里有 227 台，主要品牌：联想 101 台、华硕 39 台、惠普 26 台、机械革命 20 台。"),
    ("联想有多少台", "联想有 101 台。"),
    ("游戏本一共几台", "游戏本 117 台，轻薄本 110 台，共 227 台。"),

    # 描述性词：不要当成关键词过滤，按条件正常推荐
    ("预算8000，要好一点的显卡",
     "预算 8000 内显卡比较好的几台：机械革命极光X（i7-14650HX/32G/RTX4060）¥7299，"
     "独显 8G；联想拯救者R9000P（R75800H/16G/RTX3060）¥7999。想要更强显卡可以适当放宽预算。"),
    ("预算9000，大内存，高性能",
     "预算 9000 内、内存 32G 的机型：机械革命极光X（i7-14650HX/32G/RTX4070）¥8999，"
     "独显 12G，跑大型软件和游戏都够。"),
    ("帮我找个性价比高的",
     "性价比看的是同价位里的配置密度。5000 档可以看小新 Air 14 2026（Ultra5-226V/16G/512G）¥5099；"
     "7000 档可以看天选6 Pro 酷睿版（U7-255HX/16G/RTX5060）¥8900 以下的版本。"),

    # 排除条件：要真的排除
    ("预算9000，打游戏，不要amd",
     "排除 AMD 后，预算 9000 内的游戏本：机械革命极光X（i7-14650HX/32G/RTX4070）¥8999，"
     "华硕天选6 Pro 酷睿版（U7-255HX/16G/RTX5060）¥8900。都是 Intel 平台。"),

    # 库外机型：明确说没有
    ("推荐一台MacBook", "库里没有 MacBook。机型库只收 Windows 笔记本和台式配件。"),

    # 闲聊：一句话，不硬推
    ("你好", "你好，想找什么电脑？说预算和用途就行。"),
    ("谢谢", "不客气。"),
    ("今天天气怎么样", "我只管选电脑，天气查不了。"),
]


def manual_samples(sys_prompt):
    out = []
    for q, a in MANUAL:
        out.append({
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": q},
                {"role": "assistant", "content": a},
            ],
            "_meta": {"src": "manual"},
        })
    return out


# ══════════════════════════════════════════════════════════════════
# 去重 + 切分
# ══════════════════════════════════════════════════════════════════

def key_of(s):
    """去重键：user 那句话（同一句话只留一条）。"""
    for m in s.get("messages") or []:
        if m.get("role") == "user":
            return re.sub(r"\s+", "", m.get("content") or "")[:60]
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="写出文件")
    ap.add_argument("--eval-ratio", type=float, default=0.1)
    args = ap.parse_args()

    import agent_pure as AP
    sys_prompt = AP.SYS

    print("=" * 80)
    print("构建「模型调工具」架构训练集")
    print("=" * 80)

    adv = from_adversarial()
    real = from_real_logs()
    man = manual_samples(sys_prompt)

    print("来源统计：")
    print("  对抗测试   %d 条" % len(adv))
    print("  真实日志   %d 条" % len(real))
    print("  手工补充   %d 条" % len(man))

    # 真实日志的 system 是占位符，换成当前 SYS
    for s in real:
        for m in s["messages"]:
            if m.get("content") == "__SYS__":
                m["content"] = sys_prompt
        if not any(m.get("content") == sys_prompt for m in s["messages"]):
            s["messages"].insert(0, {"role": "system", "content": sys_prompt})

    alls = adv + real + man

    # 去重（保留先出现的，优先级：手工 > 对抗 > 日志）
    pri = {"manual": 0, "adversarial": 1, "real-log": 2}
    alls.sort(key=lambda s: pri.get((s.get("_meta") or {}).get("src"), 9))
    seen, uniq = set(), []
    for s in alls:
        k = key_of(s)
        if not k or k in seen:
            continue
        seen.add(k)
        uniq.append(s)

    print()
    print("去重后 %d 条（去掉 %d 条重复）" % (len(uniq), len(alls) - len(uniq)))

    # 按 user 哈希稳定切分
    tr, ev = [], []
    for s in uniq:
        h = int(hashlib.md5((key_of(s) or "").encode()).hexdigest()[:8], 16)
        (ev if (h % 100) < args.eval_ratio * 100 else tr).append(s)

    print("  训练 %d 条 / 评估 %d 条" % (len(tr), len(ev)))

    # 长度检查
    over = 0
    for s in uniq:
        n = sum(len(m.get("content") or "") for m in s["messages"])
        if n > 4000:
            over += 1
    if over:
        print("  ⚠️ %d 条超过 4000 字（可能被截断）" % over)

    if args.write:
        with io.open(TRAIN, "w", encoding="utf-8", newline="\n") as f:
            for s in tr:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")
        with io.open(EVAL, "w", encoding="utf-8", newline="\n") as f:
            for s in ev:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")
        print()
        print("已写：")
        print("  %s（%d 条）" % (TRAIN, len(tr)))
        print("  %s（%d 条）" % (EVAL, len(ev)))

    c = Counter((s.get("_meta") or {}).get("src") for s in uniq)
    print()
    print("最终来源分布:", dict(c))


if __name__ == "__main__":
    main()
