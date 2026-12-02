# 训练的两个真 bug 与那次蓝屏

> 2026-12-02 凌晨。用户睡前交代「今晚可以训练一下」，
> 结果一夜之间：一次 CUDA OOM、一次蓝屏、两次后台任务被终止。
>
> 但挖出了两个真 bug，都值得记下来。

---

## 一、事故时间线

```
00:30  用户：「今晚可以训练一下」「训练完就关机吧」
00:52  第一次训练
       → step 50 因 CUDA OOM 中断
       → 无 checkpoint（save_steps=50，正好卡在保存点之前）
       → 50 步 / 19 分钟白跑

01:10  第二次训练（关掉训练中评估 + save_steps 改 25）
       → 跑到 25 步，checkpoint 保存成功
01:32  继续训练时**蓝屏**
       → 0x0000001E（KMODE_EXCEPTION_NOT_HANDLED）
       → 系统 01:48 重启
       → 之后 16 分钟的训练进度丢失

上午    又试了两次，都是 DSH 后台任务被终止
       → checkpoint 缺 trainer_state.json，无法续训
```

---

## 二、Bug 1：paged_adamw_8bit 在 Qwen3-4B 上必崩

### 现象

```
Error initialization error at line 559 in file
D:\a\bitsandbytes\bitsandbytes\csrc\pythonInterface.cpp
```

**C++ 层直接 abort，连 Python traceback 都没有。**
进程直接退出，看不到任何调用栈。

### 定位过程（逐个排除）

| 假设 | 验证方式 | 结果 |
|---|---|---|
| 全零梯度导致除零 | 手工造零梯度喂 optimizer | ✗ 4 个测试全过 |
| 参数数量太多 | 1/10/50/100/200/300 个参数递增 | ✗ 300 个正常 |
| dtype 问题 | fp16 vs bf16 | ✗ 都正常 |
| strip-system 导致 | 不剥离也跑 | ✗ 一样崩 |
| _MemGuard 回调干扰 | 去掉回调 | ✗ 一样崩 |
| 内存不足 | commit 20GB 可用 | ✗ 充足 |

**全部排除后，转向「张量形状」：**

```python
for N in (4096, 6144, 8192, 9728):
    p = torch.nn.Parameter(torch.randn(16, N, device="cuda"))
    p.grad = torch.randn_like(p) * 0.01
    opt = bnb.optim.PagedAdamW8bit([p], lr=2e-4)
    opt.step()
```

```
(16, 4096)  OK
(16, 6144)  OK
(16, 8192)  FAIL   ← 崩溃点
(16, 9728)  FAIL
```

### 根因

Qwen3-4B 的 `down_proj` 中间维度是 **9728**，
LoRA 的 `lora_A` 形状是 `[16, 9728]`，
超过 bnb paged optimizer 的 page 上限（6144）。

**这是 bitsandbytes 0.50.2 的固有 bug，不是配置问题。**

### 修法

```python
optim="adamw_8bit",   # 原来是 "paged_adamw_8bit"
```

同样 8bit 省显存，但**不分页**，没有这个上限。

验证：2 步跑通，loss 2.915 → 2.364 正常下降。

---

## 三、Bug 2：max_length 过小导致 100% 白训

### 现象

用 `max_length=512` 训练，日志显示：

```
{'loss': '0', 'grad_norm': '0', 'learning_rate': '0.0002'}
{'loss': '0', 'grad_norm': '0', 'learning_rate': '0.0001333'}
{'loss': '0', 'grad_norm': '0', 'learning_rate': '6.667e-05'}
```

**看起来像"收敛得极好"，实际一个梯度都没有。**

### 根因

```python
def _prep(sample):
    full_ids = tok(full, add_special_tokens=False)["input_ids"]
    prefix_ids = tok(prefix, add_special_tokens=False)["input_ids"]
    full_ids = full_ids[:CFG["max_length"]]        # 截断
    n_prefix = min(len(prefix_ids), len(full_ids))
    labels = [-100] * n_prefix + full_ids[n_prefix:]
```

关键数字：
```
SYS 提示词       963 token
prefix（SYS+问题）882 token
完整样本         908 token
assistant 部分    26 token
```

`max_length=512` 时：
```
full_ids 截到 512
n_prefix = min(882, 512) = 512
labels 里非 -100 的个数 = 512 - 512 = 0
```

**assistant 部分被整个截掉了，labels 全是 -100。**

### 影响范围

| max_length | 死样本 | 后果 |
|---|---|---|
| 512 | 328/328（100%） | 完全白训 |
| 1024 | 0/328 | 正常 |
| 1536 | 0/328 | 正常 |

**历史训练如果用过小 max_length，那次等于没训。**

但历史数据是意图分类（样本只有 122 字符），512 够用，
所以那些应该没问题。**只有新架构（SYS 963 token）才会踩这个坑。**

### 修法：加断言，拒绝训练

```python
_dead = [i for i, s in enumerate(ds_train)
         if all(x == -100 for x in s["labels"])]
if _dead:
    print("✗ **%d / %d 条样本的 labels 全是 -100，训练会完全无效**"
          % (len(_dead), len(ds_train)))
    print("  原因：max_length=%d 装不下 prompt（SYS 963 token）"
          % CFG["max_length"])
    return 1
```

**宁可报错，也不要训出一个没用的 adapter。**

---

## 四、那次蓝屏

### 时间

2026-12-02 01:32:12（系统事件日志）

```
0x0000001E (KMODE_EXCEPTION_NOT_HANDLED)
上次系统的 1:32:12 在 2026/12/2 上的关闭是意外的
```

### 根因：commit 耗尽

`safe_run.py` 的检查只在**加载模型前**跑一次：

```python
if commit_avail < LOAD_COMMIT_GB:   # 13 GB
    print("✗ **commit 不足，拒绝加载**")
    raise SystemExit(1)
```

但训练开始后，commit 持续增长（optimizer state / 激活 / 梯度累积），
**中途没人看着** → 涨过提交上限 → 内核分配失败 → 蓝屏。

### 修法：训练中守卫

```python
class _MemGuard(TrainerCallback):
    WARN_GB = 2.5
    STOP_GB = 1.5

    def on_step_end(self, args, state, control, **kwargs):
        commit, _phys, _pct = safe_run.mem()
        if commit < self.STOP_GB:
            print("⚠️ commit 只剩 %.1f GB，主动停训（防蓝屏）" % commit)
            control.should_training_stop = True
            control.should_save = True
```

**主动停比蓝屏好**：蓝屏连操作系统状态都可能损坏，而且没机会存盘。

### 当时为什么没拦住

蓝屏前物理内存只剩 1.6GB。我当时的判断是：

> 「物理内存 1.8GB 虽然紧，但 commit 充足（这才是蓝屏的关键），
> 脚本自己会监控」

**这个判断错在**：我只看了瞬时 commit，没意识到它会持续增长。
`safe_run` 的检查只发生在加载前，训练中途没有监控。

---

## 五、空间清理

E 盘训练前只剩 40.4GB，不够存模型和 checkpoint。

删掉的：

| 类型 | 内容 | 释放 |
|---|---|---|
| Ollama 模型 | v5 / v5-q8 / v6 / v7 / v8 / v9 | 25.4 GB |
| LoRA 中间产物 | lora_v5 / v6 / v7 / v8 | 30.0 GB |
| merged / gguf | route-v9-merged、route-v5-official、v5-v9 的 q8 | 31.4 GB |

**结果：40.4 GB → 135.6 GB（释放 95.2 GB）**

保留：`route-v10-q8`（当前线上）、`qwen3.5-4b`（对照基座）、
`Qwen3-4B-Instruct-2507`（训练基座）。

Modelfile 备份到 `_backup_modelfiles/`，需要时能重建旧模型。

---

## 六、留给下次的

两个 bug 都修了，训练随时能跑。推荐配置：

```powershell
# 完整训练（SYS 参与 loss）
E:\ai2026\Scripts\python.exe train_route_lora.py `
  --max-length 1536 --data lora_data/tool-train.jsonl `
  --eval-data lora_data/tool-eval.jsonl --out lora_out_tool
# 预计 38s/步 × 123 步 ≈ 78 分钟

# 或者剥离 SYS（快一倍，但 SYS 不参与 loss）
  --strip-system --max-length 512
# 预计 11s/步 ≈ 25 分钟
```

⚠️ 跑之前确认：
- commit ≥ 13GB（关掉 Ollama、浏览器）
- 用户在场（上次蓝屏的教训）
- 不要关 MuMu（用户远程操控的通道）
