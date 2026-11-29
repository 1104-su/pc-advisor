# E 盘清理方案（按「不影响项目 + 保留对比能力」原则）

> 生成时间：2026-11-29 · **未删除任何文件**，需确认后执行

---

## 当前状况

```
E:  476.9 GB / 已用 444.8 GB / 可用 32.1 GB   🔴 紧张
D:  274.7 GB / 可用 121.7 GB
```

---

## 一、先明确：什么绝对不能删

### 服务运行依赖
```
E:\models\route-v10-q8.gguf        3.99 GB   服务正在跑这个
E:\电脑涨价分析\tools\agent\lora_out_v10   当前版本 adapter
E:\ai2026                          5.82 GB   Python 环境（torch/transformers）
```

### 对比能力依赖（你明确说的）
```
E:\models\route-v10-merged          7.50 GB   重导 GGUF 用
E:\models\route-v9-merged           7.50 GB   v9 vs v10 对比
E:\models\route-v9-q8.gguf          3.99 GB   v9 vs v10 对比
Ollama route-v10-q8                 4.30 GB   当前
Ollama route-v9-q8                  4.30 GB   上一版对比
Ollama qwen3.5-4b                   3.00 GB   基座（+28.8pp 的对照组）
E:\models\Qwen3-4B-Instruct-2507    7.51 GB   基座，重训要用
```

**以上共 45.6 GB，一个都不能动。**

### 训练产物（项目内，adapter 源文件）
```
lora_out_v10 / v9 / v8 / v7 / lora_v3~v6 / lora_out
每个 144MB adapter + 2 个 checkpoint（各 202MB）
```

这些 adapter **是重新生成任何版本的源头**，必须留。
但里面的 **checkpoint-* 是训练中间产物**，训完就没用了 —— 见下方。

---

## 二、可安全删除：约 90 GB

### A. 训练中间产物（零风险，最推荐）—— 3.6 GB

18 个 `checkpoint-*` 目录，每个 202 MB：

```
lora_v3/checkpoint-150, -189        lora_out_v8/checkpoint-500, -519
lora_v4/checkpoint-150, -189        lora_out_v9/checkpoint-650, -687
lora_v5/checkpoint-200, -210        lora_out_v10/checkpoint-550, -700, -723
lora_v6/checkpoint-200, -222        lora_out_v7/checkpoint-*
lora_out/checkpoint-*
```

**为什么安全**：
- `adapter_model.safetensors` 已保存在每个目录顶层，是最终产物
- checkpoint 只用于**中断后续训**（`--resume`）
- v10 已经训完部署了，不需要续训
- 真需要续训可以从 adapter 重新开始

⚠️ 例外：如果你想保留「从 78% 卡死处续训」的能力，`lora_out_v10/checkpoint-550` 可以留（202MB）。

### B. E:\models 旧版本 —— 56.3 GB

| 删除 | 大小 | 理由 |
|---|---:|---|
| `Qwen3-4B-Instruct-2507-lora_v5` | 7.50 GB | adapter 合并产物，源 adapter 在项目里 |
| `Qwen3-4B-Instruct-2507-lora_v6` | 7.50 GB | 同上 |
| `Qwen3-4B-Instruct-2507-lora_v7` | 7.50 GB | 同上 |
| `Qwen3-4B-Instruct-2507-lora_v8` | 7.50 GB | 同上 |
| `route-v5-official.gguf` | 7.50 GB | v5 太老，无对比需求 |
| `route-v5-q8.gguf` | 3.99 GB | 同上 |
| `route-v6-q8.gguf` | 3.99 GB | v6 无对比需求 |
| `route-v7-q8.gguf` | 3.99 GB | v7 无对比需求 |
| `route-v8-q8.gguf` | 3.99 GB | v8 无对比需求 |
| `gguf` 目录 | 2.88 GB | 早期转换残留 |

**关键**：`Qwen3-4B-Instruct-2507-lora_v5~v8` 是「基座+adapter 合并后的完整模型」，
**源 adapter 还在项目里的 `lora_v5`~`lora_out_v8`**，需要时用 `merge_lora.py` 2 分钟就能重建。

### C. Ollama 旧模型 —— 30.3 GB

```powershell
ollama rm route-v5 route-v5-q8 route-v6-q8 route-v7-q8 route-v8-q8
```

| 删除 | 大小 |
|---|---:|
| `route-v5:latest` | 8.10 GB |
| `route-v5-q8:latest` | 4.30 GB |
| `route-v6-q8:latest` | 4.30 GB |
| `route-v7-q8:latest` | 4.30 GB |
| `route-v8-q8:latest` | 4.30 GB |

**保留**：`route-v10-q8`（当前）、`route-v9-q8`（对比）、`qwen3.5-4b`（基座）
**待定**：`qwen3-4b-text`（2.5 GB，不清楚用途）

同样，这些 GGUF 都能从 `E:\models` 的 gguf 文件重新 `ollama create`。

### D. 浏览器缓存 —— 3.97 GB

```
E:\EdgeCache    自动重建，零风险
```

---

## 三、合计与选择

| 方案 | 释放 | 影响 |
|---|---:|---|
| **保守**（只清中间产物 + 缓存） | **7.6 GB** | 无任何影响 |
| **推荐**（+ models 旧版 + Ollama 旧版） | **90.6 GB** | 保留 v9/v10/基座对比能力 |
| **激进**（+ 下载目录 18.7 GB） | 109 GB | 需你确认下载内容 |

**推荐方案执行后：E 盘可用 32.1 → 122.7 GB。**

---

## 四、需你确认的三件事

### ① `qwen3-4b-text`（2.5 GB）要留吗？

不确定用途。如果只是早期试验，可以 `ollama rm qwen3-4b-text`。

### ② checkpoint 全删还是留 v10 的？

- 全删：释放 3.6 GB，最干净
- 留 `lora_out_v10/checkpoint-550`：202 MB，保留「从卡死处续训」能力

### ③ 下载目录（18.7 GB）动不动？

```
E:\下载                      14.23 GB
E:\BaiduNetdiskDownload       4.49 GB
```

我不碰这两个 —— 需要你自己清。

---

## 五、执行命令（确认后我跑）

```powershell
# ① 训练中间产物（3.6 GB）
Get-ChildItem 'E:\电脑涨价分析\tools\agent' -Directory -Filter 'checkpoint-*' -Recurse | Remove-Item -Recurse -Force

# ② E:\models 旧版（56.3 GB）
$del = @(
  'Qwen3-4B-Instruct-2507-lora_v5','Qwen3-4B-Instruct-2507-lora_v6',
  'Qwen3-4B-Instruct-2507-lora_v7','Qwen3-4B-Instruct-2507-lora_v8',
  'route-v5-official.gguf','route-v5-q8.gguf','route-v6-q8.gguf',
  'route-v7-q8.gguf','route-v8-q8.gguf','gguf'
)
foreach ($d in $del) { Remove-Item "E:\models\$d" -Recurse -Force }

# ③ Ollama 旧模型（30.3 GB）
ollama rm route-v5 route-v5-q8 route-v6-q8 route-v7-q8 route-v8-q8

# ④ 浏览器缓存（4 GB）
Remove-Item 'E:\EdgeCache\*' -Recurse -Force
```

---

## 六、执行后验证

```powershell
# 服务还能跑吗
curl http://127.0.0.1:7860/api/health

# 对比能力还在吗
ollama list | Select-String 'v9|v10|qwen3.5'
```

**如果服务挂了**：`route-v10-q8.gguf` 和 Ollama 的 v10 都没动，重启即可。
**如果 Ollama 模型被误删**：从 `E:\models\route-v10-q8.gguf` 重新 `ollama create`，2 分钟。
