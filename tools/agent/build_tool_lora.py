# -*- coding: utf-8 -*-
"""build_tool_lora.py —— 为「模型调工具」架构构建训练集

## 🔴 2026-12-02 重大修正：第一版训练失败的原因

第一版训了 15 分钟，结果是 67/75（89%），**比 v10 的 72/75（96%）更差**。
8 条失败全是「统计题没调工具」，而且编造了答案：

    有没有ROG枪神 → 答「11 台」      ← 编的，实际 7 台
    有外星人吗    → 答「11 台」      ← 编的，实际 1 台

### 根因：87% 的样本里没有工具调用

    训练样本 350 条
      有工具记录    45 条（13%）
      没工具记录   305 条（87%）← 这些在教模型「不调工具直接答」

**更糟的是我自己写的 manual 样本**：为了示范「正确答案」，我写的是

    {"role": "user", "content": "库里有哪些品牌"}
    {"role": "assistant", "content": "库里有 227 台，主要品牌：联想 101 台..."}

这个格式里**没有「调用工具」这一步**。模型学到的是「看到这类问题直接说答案」。

### 修法：给每条样本补上完整的工具调用轨迹

Qwen 的 chat template 支持 tool_calls（实测通过）：

    <|im_start|>assistant
    <tool_call>
    {"name": "stats", "arguments": {"field": "brand"}}
    </tool_call><|im_end|>
    <|im_start|>user
    <tool_response>
    共 227 台，品牌分布：联想 101 台
    </tool_response><|im_end|>
    <|im_start|>assistant
    库里有 227 台，联想 101 台。<|im_end|>

所以样本要改成：

    user  →  问
    assistant(tool_calls)  →  调什么工具
    tool  →  工具返回什么
    assistant  →  基于数据回答

## 这个脚本做什么

从三个来源收集，**每个来源都补上工具调用轨迹**：

  ① 对抗测试样本（adv-*.jsonl）—— 已经有 tools 记录，直接转格式
  ② 真实日志（auto-*.jsonl）—— 从问题推断该调什么工具，重新执行拿真实数据
  ③ 手工样本 —— 同上，不再只写答案

## 输出

标准 messages 格式，含 tool_calls 和 tool 消息，
train_route_lora.py 能直接吃。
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
# 核心：把「问题 + 答案」重建成「问题 + 工具调用 + 工具结果 + 答案」
# ══════════════════════════════════════════════════════════════════

def _infer_tools(question, answer):
    """从问题和答案推断：这条样本应该调哪些工具。

    返回 [(工具名, 参数字典, 工具返回内容), ...]

    🔴 关键：**真的去执行工具拿真实数据**，不要编。
       这样训练样本里的工具返回就是真的，模型学到的是
       「查了才说」，而不是「记住答案」。
    """
    import pure_tools as T
    import agent_pure as AP

    q = str(question or "")
    a = str(answer or "")
    steps = []

    # ① 统计类
    if re.search(r"几台|多少台|平均|分布|最便宜|最贵|统计|一共|最轻|多重|"
                 r"销量|性价比|最强|最大|最好|最高|最低|排名", q):
        # 判断统计哪个字段
        if re.search(r"品牌|哪些牌子", q):
            field = "brand"
        elif re.search(r"显卡|GPU|rtx", q, re.I):
            field = "gpu"
        elif re.search(r"cpu|处理器|芯片", q, re.I):
            field = "cpu"
        elif re.search(r"价格|多少钱|便宜|贵", q):
            field = "price"
        elif re.search(r"重|kg|轻", q):
            field = "weight"
        elif re.search(r"品类|游戏本|轻薄本", q):
            field = "cat"
        else:
            field = "price"
        # 提取关键词（品牌名）
        kw = None
        for b in ("联想", "华硕", "惠普", "机械革命", "戴尔", "荣耀",
                  "华为", "微星", "小米", "七彩虹", "宏碁", "雷神",
                  "神舟", "ROG", "外星人"):
            if b in q:
                kw = b
                break
        args = {"field": field}
        if kw:
            args["keyword"] = kw
        try:
            res = T.t_stats(field, keyword=kw)
        except Exception:
            res = ""
        if res:
            steps.append(("stats", args, res))

    # ② 清单/推荐类
    elif re.search(r"列|推荐|有什么|哪些|看看|前几台|这几台|"
                   r"\d{3,6}\s*(?:元|块)?的|上课用|办公用|打游戏|"
                   r"要(?:一台|个)|想买|求推荐|"
                   r"预算\s*\d{3,6}|配一台|装机|买个|弄个|搞一台", q):
        budget = None
        m = re.search(r"(\d{3,6})\s*(?:元|块|以内|以下|左右)?", q)
        if m:
            budget = int(m.group(1))
        cat = None
        if re.search(r"游戏本|打游戏|电竞", q):
            cat = "gaming"
        elif re.search(r"轻薄本|办公|便携", q):
            cat = "thin"
        kw = None
        for b in ("联想", "华硕", "惠普", "机械革命", "戴尔", "荣耀",
                  "华为", "微星", "小米", "七彩虹", "宏碁", "雷神"):
            if b in q:
                kw = b
                break
        args = {"limit": 10}
        if budget:
            args["budget"] = budget
        if cat:
            args["cat"] = cat
        if kw:
            args["keyword"] = kw
        try:
            res = T.t_search_models(**args)
        except Exception:
            res = ""
        if res:
            steps.append(("search_models", args, res))

    # ③ 单台细节
    elif re.search(r"多重|保修|屏幕|多少钱|能加内存|续航|接口|"
                   r"怎么样|如何|好不好|值不值|适合|行不行|"
                   r"加内存|升级|换硬盘|散热|噪音|发热|重量|尺寸", q):
        # 从问题或答案里提取机型名
        nm = None
        # 优先从问题里提：中文品牌 + 英文系列 + 数字
        for _pat in (
            r"([\u4e00-\u9fff]{2,6}(?:Pro|Air|Book|Plus|Max)?\s*\d{1,2}"
            r"(?:\.\d)?)",
            r"([A-Za-z]{2,10}\s*\d{1,2})",
            r"([\u4e00-\u9fff]{2,10}(?:Pro|Air|Book|Plus|Max))",
        ):
            m = re.search(_pat, q)
            if m:
                nm = m.group(1).strip()
                break
        if not nm:
            # 从答案里找
            m = re.search(r"「([^」]{4,30})」", a) or \
                re.search(r"([\u4e00-\u9fff]{2,10}[（(][^）)]{4,40}[）)])", a)
            if m:
                nm = m.group(1)
        if nm:
            try:
                res = T.t_get_model(nm)
            except Exception:
                res = ""
            if res and "没找到" not in res:
                steps.append(("get_model", {"name": nm}, res))

    return steps


def to_trajectory(question, answer, steps, sys_prompt):
    """把一步问答 + 工具调用轨迹拼成训练样本。"""
    msgs = [{"role": "system", "content": sys_prompt},
            {"role": "user", "content": question}]
    for name, args, res in steps:
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"function": {"name": name,
                                                  "arguments": args}}]})
        msgs.append({"role": "tool", "content": str(res)[:2000],
                     "tool_name": name})
    msgs.append({"role": "assistant", "content": answer})
    return {"messages": msgs}


# ══════════════════════════════════════════════════════════════════
# 三个来源
# ══════════════════════════════════════════════════════════════════

def from_adversarial(sys_prompt):
    """对抗测试通过的样本 —— 已经有 tools 记录，但只有名字没有参数。

    重新跑一遍工具拿真实数据。
    """
    out = []
    for p in glob.glob(os.path.join(DIR, "adv-2026-*.jsonl")):
        if "fail" in p:
            continue
        for s in load_jsonl(p):
            msgs = s.get("messages") or []
            q = a = None
            for m in msgs:
                if m.get("role") == "user":
                    q = m.get("content")
                elif m.get("role") == "assistant":
                    a = m.get("content")
            if not q or not a:
                continue
            steps = _infer_tools(q, a)
            if not steps:
                continue
            out.append(to_trajectory(q, a, steps, sys_prompt))
    return out


def from_real_logs(sys_prompt):
    """真实日志 —— 旧架构的输出，但问题是真的。

    做法：拿问题 → 推断该调什么工具 → 真的执行 → 用日志里的答案。
    """
    LEAK = re.compile(r"判据[:：]|我犯的错|不许自己写|所以回答要|下一步[:：]")
    out = []
    for p in sorted(glob.glob(os.path.join(DIR, "auto-2026-*.jsonl"))):
        for r in load_jsonl(p):
            text = (r.get("text") or "").strip()
            reply = (r.get("reply") or "").strip()
            if not text or not reply or len(reply) < 10:
                continue
            if LEAK.search(reply) or "调用失败" in reply:
                continue
            steps = _infer_tools(text, reply)
            if not steps:
                continue
            out.append(to_trajectory(text, reply, steps, sys_prompt))
    return out


# 手工样本：现在带工具调用
MANUAL = [
    ("最便宜的笔记本多少钱", "stats", {"field": "price"},
     "最便宜的笔记本是 1999 元，惠普 11-F011TU。"),
    ("平均价格多少", "stats", {"field": "price"},
     "全库 227 台，平均价格 11456 元，中位价 8888 元。"),
    ("RTX5060的机器有几台", "stats", {"field": "gpu", "keyword": "RTX5060"},
     "库里带 RTX 5060 的机型有 41 台。"),
    ("库里有哪些品牌", "stats", {"field": "brand"},
     "库里有 227 台，主要品牌：联想 101 台、华硕 39 台、惠普 26 台、机械革命 20 台。"),
    ("联想有多少台", "stats", {"field": "brand", "keyword": "联想"},
     "联想有 101 台。"),
    ("游戏本一共几台", "stats", {"field": "cat"},
     "游戏本 117 台，轻薄本 110 台，共 227 台。"),
    ("最轻的笔记本是哪个", "stats", {"field": "weight"},
     "最轻的是华为 MateBook Pro S，重 0.80kg。"),
]


def manual_samples(sys_prompt):
    import pure_tools as T
    out = []
    for q, tool, args, ans in MANUAL:
        try:
            if tool == "stats":
                res = T.t_stats(args.get("field"), keyword=args.get("keyword"))
            elif tool == "search_models":
                res = T.t_search_models(**args)
            else:
                res = ""
        except Exception:
            res = ""
        if not res:
            continue
        out.append(to_trajectory(q, ans, [(tool, args, res)], sys_prompt))
    return out


# ══════════════════════════════════════════════════════════════════
# 去重 + 切分
# ══════════════════════════════════════════════════════════════════

def key_of(s):
    for m in s.get("messages") or []:
        if m.get("role") == "user":
            return re.sub(r"\s+", "", m.get("content") or "")[:60]
    return None


def has_tool_trace(s):
    """样本里必须真的有工具调用。"""
    for m in s.get("messages") or []:
        if m.get("tool_calls") or m.get("role") == "tool":
            return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--eval-ratio", type=float, default=0.1)
    args = ap.parse_args()

    import agent_pure as AP
    sys_prompt = AP.SYS

    print("=" * 78)
    print("构建「模型调工具」训练集（含完整工具调用轨迹）")
    print("=" * 78)

    adv = from_adversarial(sys_prompt)
    real = from_real_logs(sys_prompt)
    man = manual_samples(sys_prompt)

    print("来源统计（都已补工具调用轨迹）：")
    print("  对抗测试   %d 条" % len(adv))
    print("  真实日志   %d 条" % len(real))
    print("  手工补充   %d 条" % len(man))

    alls = man + adv + real

    # 去重
    seen, uniq = set(), []
    for s in alls:
        k = key_of(s)
        if not k or k in seen:
            continue
        seen.add(k)
        uniq.append(s)

    # 🔴 关键校验：每条必须有工具调用
    no_tool = [s for s in uniq if not has_tool_trace(s)]
    if no_tool:
        print()
        print("  🔴 %d 条没有工具调用轨迹，丢弃" % len(no_tool))
        uniq = [s for s in uniq if has_tool_trace(s)]

    print()
    print("去重后 %d 条（全部含工具调用轨迹）" % len(uniq))

    # 切分
    tr, ev = [], []
    for s in uniq:
        h = int(hashlib.md5((key_of(s) or "").encode()).hexdigest()[:8], 16)
        (ev if (h % 100) < args.eval_ratio * 100 else tr).append(s)

    print("  训练 %d 条 / 评估 %d 条" % (len(tr), len(ev)))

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


if __name__ == "__main__":
    main()
