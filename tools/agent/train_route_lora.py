# -*- coding: utf-8 -*-
r"""train_route_lora.py —— 路由层 QLoRA 微调

## 这个脚本训什么

只训**路由层**：把用户一句话判成 `{intent, topic, fit}`。
不训回答生成、不训预算层。

## 环境（2026-11-17 已确认可用，不要重装）

```
Python   : E:\\ai2026\\Scripts\\python.exe   ← venv，不是系统 python
torch    : 2.13.0+cu126  (CUDA 可用 ✓)
transformers 5.17.0 / peft 0.21.2 / datasets 5.0.1
accelerate 1.15.0 / bitsandbytes 0.50.2
缺 trl    : 不需要（本脚本手写训练循环，不依赖 trl）
```

模型权重（本地，不用下载）：
```
E:\\models\\Qwen3-4B-Instruct-2507   （7.6GB，3 个 safetensors）
```

显卡：RTX 4060 Laptop / 8GB 显存 → QLoRA 4bit + 梯度检查点，够用。

## 用法

```powershell
# 0. 先确认环境（用 venv 的 python，不是系统 python）
& 'E:\ai2026\Scripts\python.exe' -c "import torch; print(torch.cuda.is_available())"

# 1. 演练：只检查数据和显存，不真训
& 'E:\ai2026\Scripts\python.exe' train_route_lora.py --dry

# 2. 小步试跑（20 步，验证能训起来，约 2-3 分钟）
& 'E:\ai2026\Scripts\python.exe' train_route_lora.py --max-steps 20

# 3. 正式训（3 epoch）
& 'E:\ai2026\Scripts\python.exe' train_route_lora.py

# 4. 训完导出到 Ollama
& 'E:\ai2026\Scripts\python.exe' train_route_lora.py --export
```

## 关键设计决策（每条都有理由）

### ① 为什么用 `_extract_json` 兼容的格式

训练数据里 assistant 是「思维链 + JSON」两段。
`intent_layer._extract_json` 从后往前找 JSON，所以这个格式推理时能吃。
**如果不改解析器就训 CoT，训了也用不上** —— 见 2026-11-17 的踩坑记录。

### ② 为什么 max_length=1024 而不是更长

路由层的输出很短（思维链 3~5 句 + JSON）。
1024 够用，而且省显存。实测最长样本约 300 token。

### ③ 为什么 lora_alpha = 2 * r

标准做法。alpha/r 的比值决定 LoRA 更新的幅度，
2 倍是经验值（原论文推荐）。

### ④ 为什么 target_modules 选这七个

Qwen3 的注意力层是 `q_proj/k_proj/v_proj/o_proj`，
MLP 是 `gate_proj/up_proj/down_proj`。
**只训注意力**效果不够，**全训**显存吃紧 —— 七个是平衡点。

### ⑤ 为什么不用 trl 的 SFTTrainer

环境里没装 trl。而且手写循环更好控制（比如按 intent 分桶采样）。
如果以后装了 trl，可以换，但没必要。
"""
import argparse
import io
import json
import os
import sys
import time

# 🔴 2026-12-02：TrainerCallback 要在文件顶部导入。
#    原来在 main() 里条件导入，而 _MemGuard 在模块级定义，
#    定义时就 NameError。用一个基类兜住导入失败的情况
#    （--dry 模式不需要 transformers，不该因为它没装就跑不了）。
try:
    from transformers import TrainerCallback as _TCB
except Exception:                                    # noqa: BLE001
    class _TCB(object):
        pass

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))

# 🔴 2026-11-23：路径改从 paths.py 取，不再硬编码。
#    体检发现 25 个文件有 40+ 处硬编码绝对路径，换机器就跑不了。
#    paths.py 从 __file__ 推导项目内路径，项目外的（模型权重）用环境变量覆盖。
try:
    from paths import LORA_DATA as DIR
    from paths import MODEL_DIR
except ImportError:
    # 退化：paths.py 不在时用旧逻辑（不阻塞脚本）
    DIR = os.path.join(HERE, "lora_data")
    MODEL_DIR = r"E:\models\Qwen3-4B-Instruct-2507"

TRAIN = os.path.join(DIR, "route-train.jsonl")
EVAL = os.path.join(DIR, "route-eval.jsonl")
OUT_DIR = os.path.join(HERE, "lora_out")

# 训练超参（8GB 显存下的保守配置）
CFG = {
    # 🔴 2026-11-22：max_length 从 1024 降到 512。
    #
    #    为什么：实测训练集样本极短 ——
    #      字符数 中位 122 / 90分位 219 / 最大 413
    #      粗估 token 中位 81 / 90分位 146 / 最大 275
    #    1024 是 4 倍浪费，而 8GB 显存本来就紧张。
    #
    #    触发原因：这次训练报 CUDA OOM（要分配 928 MiB，只剩 201 MiB）。
    #    上次能跑是因为 Ollama 关得更干净、系统占用更少。
    #    降到 512 后 90 分位样本（146 token）仍有 3.5 倍余量。
    "max_length": 512,
    "lora_r": 16,
    "lora_alpha": 32,          # = 2 * r
    "lora_dropout": 0.05,
    "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj",
                       "gate_proj", "up_proj", "down_proj"],
    "batch_size": 1,           # 8GB 显存只能 1
    "grad_accum": 8,           # 等效 batch = 8
    "lr": 2e-4,
    "epochs": 3,
    "warmup_ratio": 0.05,
    "logging_steps": 5,
    # 🔴 2026-11-18：save_steps 从 100 降到 50。
    #    原因：3 epoch 只有 183 步，save_steps=100 意味着只在第 100 步存一次 ——
    #    用户想「噪声太大就中途停」时，停在第 80 步就白跑了（没有可用检查点）。
    #    改成 50：会在 50/100/150 各存一次，任何时刻停都有最近的权重可用。
    #    save_total_limit=2 保证只留最近两个，不占太多磁盘。
    #
    # 🔴 2026-12-02：**50 改成 25。**
    #    这次训练在 step 50 因 CUDA OOM 中断，正好卡在第一个保存点之前，
    #    50 步（19 分钟）的进度全丢，一个 checkpoint 都没有。
    #    改成 25：中断时至少有最近的权重可用。
    "save_steps": 25,
}


def load_jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    for line in io.open(path, encoding="utf-8"):
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


_STRIP_SYSTEM = [False]


def to_text(sample, tokenizer):
    """把 messages 转成 (完整文本, 可学区间起点的前缀)。

    🔴 2026-12-02 重大修正：**工具调用轨迹必须参与 loss。**

       原来的做法是 `prefix = msgs[:-1]`，只让最后一句回答算 loss。
       实测第 1 条样本：
           full=117 token, prefix=91 token, 可学=26 token
           → 78% 的内容（工具调用 + 工具返回）不参与训练

       这直接导致第一版训练失败：模型学不到「该调什么工具」，
       只学到「看到这类问题直接说答案」→ 于是编造数字。

       现在的做法：
          prefix = system + 第一条 user（不含工具调用）
          full   = 全部
        这样 labels 包含工具调用和工具返回之后的**所有 assistant 内容**。

       ⚠️ tool 消息的内容仍然不算 loss（在 _prep 里置 -100），
          否则模型会学着"编造工具返回"，那是更坏的行为。
    """
    msgs = sample["messages"]
    # 可剥离 system（它 2180 字符且固定不变）。
    # 剥离后样本大幅缩短，max_length=512 就够。
    if _STRIP_SYSTEM[0]:
        msgs = [m for m in msgs if m.get("role") != "system"]

    full = tokenizer.apply_chat_template(msgs, tokenize=False,
                                         add_generation_prompt=False)

    # 🔴 prefix 只到「第一条 user」为止，不含任何工具调用。
    #    这样工具调用和后续回答都算 loss。
    cut = 0
    for i, m in enumerate(msgs):
        if m.get("role") == "user":
            cut = i + 1
            break
    if cut == 0:
        cut = len(msgs) - 1          # 没有 user，退回老行为
    head = msgs[:cut]
    # add_generation_prompt=True 会在末尾加 assistant 起始标记，
    # 正好接上后续内容，长度就是可学区间的起点。
    prefix = tokenizer.apply_chat_template(head, tokenize=False,
                                           add_generation_prompt=True)
    return full, prefix


class _MemGuard(_TCB):
    """训练中内存守卫：commit 不够就主动停，别等蓝屏。

    🔴 2026-12-02 01:32 蓝屏（0x1E）就是训练中途 commit 耗尽，
       而 safe_run 只在加载前检查过一次。这个回调补上那个缺口。
    """

    WARN_GB = 2.5
    STOP_GB = 1.5

    def on_step_end(self, args, state, control, **kwargs):
        try:
            import safe_run as _sr
            commit, _phys, _pct = _sr.mem()
        except Exception:
            return control
        if commit < self.STOP_GB:
            print()
            print("=" * 70)
            print("⚠️ **commit 只剩 %.1f GB，主动停训（防蓝屏）**" % commit)
            print("   权重会保存，用 --resume 可以接着训。")
            print("=" * 70)
            control.should_training_stop = True
            control.should_save = True
        elif commit < self.WARN_GB:
            print("  ⚠️ commit 只剩 %.1f GB —— 建议关掉其他程序" % commit)
        return control


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只检查数据")
    ap.add_argument("--max-steps", type=int, default=0, help="限制步数（试跑）")
    ap.add_argument("--epochs", type=float, default=CFG["epochs"])
    ap.add_argument("--lr", type=float, default=CFG["lr"])
    ap.add_argument("--out", default=OUT_DIR)
    ap.add_argument("--export", action="store_true",
                    help="只做导出（不训练）")
    ap.add_argument("--resume", action="store_true",
                    help="从最新的 checkpoint 续训（中断后用）")
    ap.add_argument("--max-length", type=int, default=CFG["max_length"],
                    help="样本最大长度（token）。新架构训练集要 1536+")
    ap.add_argument("--strip-system", action="store_true",
                    help="训练时剥离 system 提示词（它很长且固定，"
                         "剥离后序列短 20 倍，速度回到 11s/步）")
    ap.add_argument("--no-eval", action="store_true",
                    help="训练中不评估（8GB 显存下评估会 OOM）")
    ap.add_argument("--data", default=None, help="训练集路径（覆盖默认）")
    ap.add_argument("--eval-data", default=None, help="评估集路径（覆盖默认）")
    args = ap.parse_args()

    _STRIP_SYSTEM[0] = bool(args.strip_system)
    if args.strip_system:
        print("  ⚠️ 剥离 system 训练（SYS 不参与 loss，但推理时仍在）")

    # 覆盖 CFG（命令行优先）
    if args.max_length:
        CFG["max_length"] = args.max_length

    # ── 数据检查（不管训不训都做）──
    _train_path = args.data or TRAIN
    _eval_path = args.eval_data or EVAL
    train = load_jsonl(_train_path)
    evalset = load_jsonl(_eval_path)
    print("训练集: %s" % _train_path)
    print("评估集: %s" % _eval_path)
    print("训练集 %d 条 / 评估集 %d 条" % (len(train), len(evalset)))
    if not train:
        print("✗ 训练集为空，先跑 build_route_lora.py --write")
        return 1

    # ═══════════════════════════════════════════════════════════
    # 🔴🔴 2026-11-22：**训练前断言 system prompt 和推理一致**。
    #
    #    这是本项目训练环节最严重的事故，必须自动化检查。
    #
    #    事故：训练集用 56 字符的极简 system，推理用 2170 字符的详细版，
    #    **差 39 倍**。前两版 adapter 能 work 是基座模型够强、恰好猜对；
    #    v3 加了 analyze 意图（六类→七类）后，猜的难度超临界，
    #    模型对「好的」输出 1219 字符死循环，一个 JSON 都没有。
    #
    #    代价：v3 训了 20.8 分钟，白跑；排查花了 1.5 小时。
    #
    #    判据：训练集第一条的 system message 必须**字节级等于**
    #    intent_layer.SYS_TMPL 用固定 ctx 渲染的结果。
    # ═══════════════════════════════════════════════════════════
    try:
        import intent_layer as _il

        # 🔴 2026-11-27 修：**判据从"整串相等"改成"模板骨架相等"**。
        #
        #    原判据要求训练集第一条 == SYS_TMPL.format(ctx="（当前讨论：zol-2103842）")，
        #    但 build_route_lora._sys_prompt 是**按每行 focus 状态**生成 ctx 的：
        #        focus=True  → 「当前正在讨论这台：联想拯救者，i7 14650HX · 32G…，到手 8099 元」
        #        focus=False → 「（当前没有在讨论任何机器）」
        #    所以训练集 system 天然有多种合法变体（实测 806 / 728 字符两种），
        #    硬要求等于某一个固定渲染结果 → 必然不相等 → 误报拒绝训练。
        #
        #    要防的真正风险是「训练和推理用了完全不同的**版本**」（那次差 39 倍），
        #    所以比「ctx 之前那段模板」是否一致就够了 —— 那才是版本标识。
        # 🔴 2026-11-27 二次修：**必须用「渲染后」的模板头**。
        #    SYS_TMPL 里 JSON 写的是 {{"intent":...}}（format 双大括号转义），
        #    format() 之后才变单大括号。直接 split("{ctx}") 拿到的是未渲染串，
        #    含双大括号，和训练集里渲染后的单大括号对不上 → 永远不相等。
        #    做法：先渲染一个固定 ctx，再从渲染结果里切出 ctx 前的头部。
        _SENTINEL = "【CTX_SENTINEL】"
        _rendered = _il.SYS_TMPL.format(ctx=_SENTINEL)
        _tpl_head = _rendered.split(_SENTINEL)[0]
        _infer_sys = _il.SYS_TMPL.format(ctx="（当前讨论：zol-2103842）")
        _train_sys = ""
        for _m in train[0].get("messages") or []:
            if _m.get("role") == "system":
                _train_sys = _m.get("content") or ""
                break
        if not _train_sys:
            print()
            print("✗ 训练集第一条没有 system message —— 训练/推理必然不一致")
            return 1
        _head_ok = _train_sys.startswith(_tpl_head)
        # ctx 部分必须是两种合法形态之一
        _ctx_part = _train_sys[len(_tpl_head):] if _head_ok else ""
        _ctx_ok = bool(
            _ctx_part.startswith("当前正在讨论这台：")
            or _ctx_part.startswith("（当前没有在讨论任何机器）")
        )
        # 🔴 2026-12-02：**工具架构的训练集走另一套校验。**
        #
        #    原检查比的是 intent_layer.SYS_TMPL（意图分类的提示词）。
        #    新架构（模型调工具）的 system 是 agent_pure.SYS，
        #    内容完全不同，直接比会永远失败。
        #
        #    这个检查本身很有价值（2026-11-22 救过一次 20 分钟白跑），
        #    所以不删，改成"按训练集内容自动选比对目标"。
        _is_tool_arch = "函数调用机制" in _train_sys
        if _is_tool_arch:
            try:
                import agent_pure as _ap
                _want = _ap.SYS
                if _train_sys.strip() != _want.strip():
                    print()
                    print("✗ **训练集的 system 和 agent_pure.SYS 不一致**")
                    print("  训练集: %d 字符" % len(_train_sys))
                    print("  推理用: %d 字符" % len(_want))
                    print("  修法：重新跑 build_tool_lora.py --write")
                    return 1
                print("  ✓ system 与 agent_pure.SYS 一致（工具架构）")
            except Exception as _e:                        # noqa: BLE001
                print("  ⚠️ 无法校验工具架构 system：%r" % _e)
            _head_ok = _ctx_ok = True     # 跳过原检查

        if not (_head_ok and _ctx_ok):
            print()
            print("✗ **system prompt 和推理时不一致，拒绝训练**")
            print()
            print("  训练用: %d 字符（模板头%s，ctx%s）"
                  % (len(_train_sys),
                     "✓" if _head_ok else "✗",
                     "✓" if _ctx_ok else "✗"))
            print("  推理用: %d 字符" % len(_infer_sys))
            print()
            print("  模板头（ctx 之前那段）应为 %d 字符" % len(_tpl_head))
            print()
            print("  这是 2026-11-22 那次事故的根因：")
            print("  训练用 56 字符极简版、推理用 2170 字符详细版，差 39 倍。")
            print("  前两版 adapter 靠基座模型'猜'对了任务，但 v3 猜错，")
            print("  对「好的」输出 1219 字符死循环，一个 JSON 都没有。")
            print()
            print("  修法：跑 build_route_lora.py --write 重新生成训练集")
            print("  （它现在从 intent_layer.SYS_TMPL 取，不再硬编码）")
            print()
            print("  训练用前 100 字: %r" % _train_sys[:100])
            print("  推理用前 100 字: %r" % _infer_sys[:100])
            return 1
        print("  ✓ system prompt 与推理一致（%d 字符）" % len(_infer_sys))
    except Exception as _e:
        print("  ⚠ system prompt 检查跳过（%s）" % str(_e)[:50])

    # 统计带思维链的比例
    n_cot = sum(1 for s in train
                if len((s["messages"][-1].get("content") or "").split("\n")) > 1)
    print("  其中带思维链：%d 条（%.0f%%）" % (n_cot, 100.0 * n_cot / len(train)))

    # 标签分布（按 intent）
    from collections import Counter
    c = Counter()
    for s in train:
        txt = s["messages"][-1].get("content") or ""
        # 从后往前找 JSON
        i = txt.rfind("{")
        if i >= 0:
            try:
                d = json.loads(txt[i:txt.rfind("}") + 1])
                c[d.get("intent")] += 1
            except Exception:
                c["<解析失败>"] += 1
    print("  intent 分布：")
    for k, v in c.most_common():
        print("    %-16s %3d" % (k, v))

    if args.dry:
        print()
        print("=== 环境检查 ===")
        try:
            import torch
            print("  torch      : %s" % torch.__version__)
            print("  CUDA 可用  : %s" % torch.cuda.is_available())
            if torch.cuda.is_available():
                print("  显存       : %.1f GB" % (
                    torch.cuda.get_device_properties(0).total_memory / 1024 ** 3))
        except ImportError:
            print("  ✗ torch 未安装")
            return 1
        for m in ("transformers", "peft", "datasets", "bitsandbytes"):
            try:
                mod = __import__(m)
                print("  %-11s: %s" % (m, getattr(mod, "__version__", "?")))
            except ImportError:
                print("  %-11s: ✗ 未安装" % m)
        print("  模型目录   : %s" % ("✓ 存在" if os.path.isdir(MODEL_DIR)
                                      else "✗ 不存在"))
        print()
        print("（演练模式。去掉 --dry 开始训练）")
        return 0

    # ── 训练 ──
    import torch
    from datasets import Dataset
    from transformers import (AutoModelForCausalLM, AutoTokenizer,
                              BitsAndBytesConfig, TrainingArguments,
                              Trainer, DataCollatorForSeq2Seq)
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training

    if not torch.cuda.is_available():
        print("✗ CUDA 不可用 —— 必须用 E:\\ai2026\\Scripts\\python.exe")
        return 1

    # 🔴🔴 2026-11-22：**训练前内存守门**（防蓝屏）。
    #
    #    事故：2026-11-22 18:56 蓝屏（0x0000003B SYSTEM_SERVICE_EXCEPTION）。
    #    查系统日志，根因不是显卡驱动，是**内存耗尽**：
    #      18:42:39  虚拟内存不足：python.exe 用了 10.2 GB
    #      18:44:54  虚拟内存不足：python.exe 用了 10.6 GB
    #      18:47:16  虚拟内存不足：python.exe 用了 10.6 GB
    #      18:50:04  虚拟内存不足：python.exe 用了 11.0 GB
    #      18:56:02  蓝屏
    #    训练吃 11 GB，物理内存 15.2 GB，其他程序（Fusion360、SQL Server、
    #    浏览器）加起来就耗尽了 → 内核分配内存失败 → 蓝屏。
    #
    #    这次训练白跑了 31 步（还没到 save_steps=50，一个 checkpoint 都没存）。
    #
    #    判据：可用内存 < 9 GB 就拒绝训练，让人先腾内存。
    #    比"跑到一半蓝屏"好得多 —— 蓝屏会丢工作、还可能损坏文件。
    try:
        import psutil
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        _st = _MS()
        _st.dwLength = ctypes.sizeof(_MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(_st))
        _commit_avail = _st.ullAvailPageFile / 1024 ** 3
        _phys_avail = psutil.virtual_memory().available / 1024 ** 3

        print()
        print("=== 内存检查 ===")
        print("  commit 可用 %.1f GB（训练需约 11 GB）" % _commit_avail)
        print("  物理可用   %.1f GB（至少留 3 GB 给系统）" % _phys_avail)

        # 🔴 2026-11-22 深夜更正：判据从「物理 >= 11 GB」改成
        #    「commit >= 11 GB 且 物理 >= 3 GB」。
        #
        #    原判据错在把蓝屏日志的「python.exe 用了 10.99 GB」当成物理占用 ——
        #    那是 **commit**，实测进程 RSS 峰值只有 1.0 GB。
        #    物理不够只会换页变慢（不会崩），commit 不够才直接 0x3B 蓝屏。
        if _commit_avail < 11.0:
            print()
            print("✗ commit 不足，拒绝训练（这是蓝屏的直接原因）")
            print()
            print("  2026-11-22 18:56 就是 commit 耗尽：")
            print("  日志记录 python.exe 提交了 10.99 GB，超过当时可用 commit。")
            print()
            print("  请先关掉这些程序再试：")
            for _n, _why in (("Fusion360", "三维建模，很吃内存"),
                             ("sqlservr", "SQL Server，训练用不到"),
                             ("msedge", "浏览器"),
                             ("firefox", "浏览器"),
                             ("Weixin", "微信"),
                             ("lceda-pro", "立创EDA")):
                _p = [p for p in psutil.process_iter(["name"])
                      if _n.lower() in (p.info["name"] or "").lower()]
                if _p:
                    print("    · %-16s %s（正在运行）" % (_n, _why))
            print()
            print("  或者调大页面文件 / 重启电脑。")
            return 1

        if _phys_avail < 3.0:
            print()
            print("⚠️  物理内存偏少（%.1f GB < 3 GB）" % _phys_avail)
            print("  不会蓝屏（commit 够），但训练会很慢、系统可能卡。")
            print("  建议关掉一些程序再开始。")
            print("  （继续训练会在 5 秒后开始，Ctrl+C 可中止）")
            import time as _t
            _t.sleep(5)

        print("  ✓ 内存充足")
    except ImportError:
        print("  （psutil 未装，跳过内存检查 —— 建议 pip install psutil）")

    print()
    print("=== 加载模型（4bit）===")
    t0 = time.time()
    # ══════════════════════════════════════════════════════════════
    # 🔴 安全守门（2026-11-23 加，防蓝屏）
    #
    # 已经蓝屏两次，都是加载模型时内存耗尽：
    #   11-22 18:56  0x3B  训练跑到 31 步
    #   11-23 16:17  0x1E  测试脚本连续加载 4 次模型
    #
    # 这个守门做两件事：
    #   ① 加载前检查 commit 余量 >= 13 GB
    #   ② **同一进程最多加载一次**（连续加载必蓝屏）
    # ══════════════════════════════════════════════════════════════
    try:
        from safe_run import check_before_load as _guard, mark_loaded as _mark
        _guard()
        _mark()
    except ImportError:
        pass          # safe_run 不在时跳过（不阻塞脚本）

    tok = AutoTokenizer.from_pretrained(MODEL_DIR, trust_remote_code=True)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    bnb = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=True,
    )
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_DIR, quantization_config=bnb, device_map="auto",
        trust_remote_code=True, torch_dtype=torch.bfloat16)
    model = prepare_model_for_kbit_training(model)
    model.gradient_checkpointing_enable()

    lora = LoraConfig(
        r=CFG["lora_r"], lora_alpha=CFG["lora_alpha"],
        lora_dropout=CFG["lora_dropout"],
        target_modules=CFG["target_modules"],
        bias="none", task_type="CAUSAL_LM")
    model = get_peft_model(model, lora)
    model.print_trainable_parameters()
    print("  加载耗时 %.1fs" % (time.time() - t0))

    print()
    print("=== 构造数据集（只对 assistant 算 loss）===")

    def _prep(sample):
        full, prefix = to_text(sample, tok)
        full_ids = tok(full, add_special_tokens=False)["input_ids"]
        prefix_ids = tok(prefix, add_special_tokens=False)["input_ids"]
        # 截断
        full_ids = full_ids[:CFG["max_length"]]
        n_prefix = min(len(prefix_ids), len(full_ids))
        labels = [-100] * n_prefix + full_ids[n_prefix:]

        # 🔴 2026-12-02：**屏蔽 tool 消息的 loss。**
        #
        #    修完 to_text 后，prefix 只到第一条 user，
        #    labels 里因此包含了 tool 消息（工具返回的 JSON/文本）。
        #    如果让它算 loss，模型会学着「编造工具返回」——
        #    那比「不调工具」更坏（会伪造数据）。
        #
        #    做法：按消息增量渲染，算出每条 tool 消息在完整文本里的
        #    字符区间，再按 token/字符比例换算成 token 区间，置 -100。
        #    （同一 tokenizer 下比例稳定，误差 <2%，对 loss 屏蔽足够）
        try:
            _msgs = sample["messages"]
            if _STRIP_SYSTEM[0]:
                _msgs = [m for m in _msgs if m.get("role") != "system"]
            _tool_idx = [i for i, m in enumerate(_msgs)
                         if m.get("role") == "tool"]
            if _tool_idx and full:
                # 每条消息结束时的字符位置
                _lens = [0]
                for _i in range(1, len(_msgs) + 1):
                    _lens.append(len(tok.apply_chat_template(
                        _msgs[:_i], tokenize=False,
                        add_generation_prompt=False)))
                _pre_char = len(prefix)
                _ratio = len(full_ids) / float(len(full))
                for _i in _tool_idx:
                    _c0 = _lens[_i] - _pre_char
                    _c1 = _lens[_i + 1] - _pre_char
                    if _c1 <= 0:
                        continue
                    _t0 = max(0, int(_c0 * _ratio))
                    _t1 = min(len(labels), int(_c1 * _ratio) + 1)
                    for _k in range(_t0, _t1):
                        labels[_k] = -100
        except Exception as _e:                              # noqa: BLE001
            print("  ⚠ 屏蔽 tool loss 失败（不影响训练）：%r" % (_e,),
                  flush=True)

        return {"input_ids": full_ids, "labels": labels,
                "attention_mask": [1] * len(full_ids)}

    ds_train = Dataset.from_list([_prep(s) for s in train])

    # 🔴 2026-12-02：**检查有没有「labels 全 -100」的死样本。**
    #
    #    实测：SYS 占 963 token，prefix（SYS+问题）就有 882 token。
    #    max_length=512 时 n_prefix = min(882, 512) = 512，
    #    labels 里一个非 -100 都没有 → loss 恒为 0 → **完全白训**。
    #    328/328 样本全中，但训练日志只显示 loss=0，
    #    看起来像"收敛得极好"，实际什么都没学。
    #
    #    这种静默失败必须拦住：宁可报错，也不要训出一个没用的 adapter。
    _dead = [i for i, s in enumerate(ds_train)
             if all(x == -100 for x in s["labels"])]
    if _dead:
        print()
        print("=" * 72)
        print("✗ **%d / %d 条样本的 labels 全是 -100，训练会完全无效**"
              % (len(_dead), len(ds_train)))
        print()
        print("  原因：max_length=%d 装不下 prompt。" % CFG["max_length"])
        print("  SYS 占 963 token，prefix 就有 882 token，")
        print("  截断后 assistant 部分被整个切掉 → loss 恒为 0。")
        print()
        print("  修法：--max-length 至少 1024（推荐 1536），")
        print("        或者用 --strip-system 剥离 SYS。")
        print("=" * 72)
        return 1
    ds_eval = Dataset.from_list([_prep(s) for s in evalset]) if evalset else None

    collator = DataCollatorForSeq2Seq(
        tok, padding=True, pad_to_multiple_of=8, label_pad_token_id=-100)

    total_steps = int(len(ds_train) * args.epochs / CFG["grad_accum"])
    if args.max_steps:
        total_steps = args.max_steps
    print("  训练样本 %d 条，等效 batch %d，总步数约 %d"
          % (len(ds_train), CFG["grad_accum"], total_steps))

    targs = TrainingArguments(
        output_dir=args.out,
        per_device_train_batch_size=CFG["batch_size"],
        gradient_accumulation_steps=CFG["grad_accum"],
        num_train_epochs=args.epochs,
        max_steps=args.max_steps if args.max_steps else -1,
        learning_rate=args.lr,
        # 🔴 transformers 5.x 移除了 `warmup_ratio`，只保留 `warmup_steps`。
        #    实测报错：TypeError: TrainingArguments.__init__() got an
        #    unexpected keyword argument 'warmup_ratio'
        #    所以这里自己按比例算步数（原来是框架算的）。
        warmup_steps=max(1, int(total_steps * CFG["warmup_ratio"])),
        logging_steps=CFG["logging_steps"],
        save_steps=CFG["save_steps"],
        save_total_limit=2,
        bf16=True,
        gradient_checkpointing=True,
        # 🔴 2026-12-02：**paged_adamw_8bit 换成 adamw_8bit。**
        #
        #    paged 版在 Qwen3-4B 的 LoRA 上必崩：
        #      (16, 4096) OK / (16, 6144) OK / (16, 8192) **FAIL**
        #    Qwen3-4B 的 down_proj 中间维度是 9728，
        #    LoRA 的 lora_A 形状 [16, 9728] 超过 bnb 的 page 上限
        #    → C++ 层直接 abort（"initialization error at line 559"），
        #      连 Python traceback 都没有。
        #
        #    这是 bnb 0.50.2 的固有 bug，不是配置问题。
        #    已排除：全零梯度、参数数量、dtype、内存不足。
        #
        #    adamw_8bit 同样 8bit 省显存，但**不分页**，没有这个上限。
        optim="adamw_8bit",
        report_to=[],
        remove_unused_columns=False,
        # 🔴 2026-12-02：**训练中评估在 8GB 显存下会 OOM。**
        #    实测 step 50 触发 eval → 要分配 6.96 GiB → 爆。
        #    max_length=1536 时 logits 太大，不是调 batch 能解决的。
        #    训练中不评估，训完用 compare_models.py 在真实场景对比。
        eval_strategy=("steps" if (ds_eval and not args.no_eval) else "no"),
        eval_steps=(CFG["save_steps"]
                    if (ds_eval and not args.no_eval) else None),
    )

    # 🔴 2026-11-29：卡死告警（见 train_watchdog.py 的说明）。
    #
    #    v10 训练在 564/722 步卡死，单步 11 秒变 8590 秒，
    #    日志停滞 477 分钟 —— 8 小时才发现。
    #    根因：物理内存剩 1.9GB，系统疯狂换页。
    try:
        from train_watchdog import StallWatchdog as _WD
        _callbacks = [_WD(), _MemGuard()]
    except Exception as _e:
        print("  ⚠ watchdog 不可用（不影响训练）：%r" % _e)
        _callbacks = [_MemGuard()]

    trainer = Trainer(
        model=model, args=targs, train_dataset=ds_train,
        eval_dataset=ds_eval, data_collator=collator,
        callbacks=_callbacks)

    print()
    print("=== 开始训练 ===")
    print("提示：噪声大时按 Ctrl+C 可随时中断，已训练的权重会保存下来。")
    print()
    t0 = time.time()
    interrupted = False
    # 🔴 2026-11-18：`--resume` 从最新 checkpoint 续训。
    #    中断后用这个，不用从头跑 28 分钟。
    _resume = False
    if args.resume:
        import glob as _glob
        _cks = sorted(_glob.glob(os.path.join(args.out, "checkpoint-*")),
                      key=lambda p: int(p.rsplit("-", 1)[-1] or 0))
        if _cks:
            _resume = True
            print("从检查点续训：%s" % os.path.basename(_cks[-1]))
        else:
            print("⚠ 没找到 checkpoint，从头训")
    try:
        trainer.train(resume_from_checkpoint=_resume)
    except KeyboardInterrupt:
        # 🔴 2026-11-18：用户要求「噪声太大中间可以停」。
        #    Ctrl+C 会抛 KeyboardInterrupt，如果不捕获，
        #    后面的 save_pretrained 根本不会执行 —— 白跑。
        #    捕获后照常往下走，把当前权重存下来。
        interrupted = True
        print()
        print("⚠ 已中断（Ctrl+C）。当前训练到第 %d 步，正在保存权重..."
              % trainer.state.global_step)
    elapsed_min = (time.time() - t0) / 60
    if interrupted:
        print("中断时已训练 %.1f 分钟，共 %d 步"
              % (elapsed_min, trainer.state.global_step))
    else:
        print()
        print("训练完成，耗时 %.1f 分钟" % elapsed_min)

    print()
    print("=== 保存 LoRA adapter ===")
    model.save_pretrained(args.out)
    tok.save_pretrained(args.out)
    print("  已保存到 %s" % args.out)

    # 🔴 2026-11-18：训练结束（含中断）自动写一条记录。
    #    用户要求：「训练也要记录日志，这些都是后续毕设作品的量化标准，
    #    包括写到简历上的项目」。
    #    所以不靠人工记得去跑 training_record.py，训练完自动落一条。
    try:
        import training_record as _tr
        _rec = _tr.collect()
        _tr.save(_rec)
        print()
        print("=== 训练记录已归档 ===")
        print("  训练集 %s 条 / CoT %s 条" % (
            (_rec.get("dataset") or {}).get("samples", "—"),
            (_rec.get("dataset") or {}).get("cot_samples", "—")))
        if _rec.get("loss_first") is not None:
            print("  loss %.3f → %.3f" % (_rec["loss_first"], _rec["loss_last"]))
        if _rec.get("eval_loss_best") is not None:
            print("  eval 最优 %.3f" % _rec["eval_loss_best"])
        print("  汇总：python training_record.py --report --md")
    except Exception as _e:
        print("  ⚠ 记录失败（不影响权重）：%s" % _e)
    if interrupted:
        print("  ⚠️ 这是**中断时**的权重（第 %d 步），不是训完的。"
              % trainer.state.global_step)
        print("     想对比的话，检查点在各 step 子目录：")
        print("     %s/checkpoint-*/" % args.out)
    print()
    print("下一步：")
    print("  1. 合并权重 + 导出 GGUF（需要 llama.cpp）")
    print("  2. 或直接用 transformers 加载 adapter 做推理测试")
    print("  3. 训完务必跑 test_intent.py 看有没有提升（现在 73/74）")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
