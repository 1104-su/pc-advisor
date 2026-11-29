# E 盘空间清理评估

> 生成时间：2026-11-29
> **本清单只做评估，未删除任何文件。** 需你确认后才动手。

## 当前状况

```
E:  476.9 GB 总计 / 444.8 GB 已用 / 32.1 GB 可用   🔴 紧张
D:  274.7 GB 总计 / 121.7 GB 可用                   有空间
C:  200.0 GB 总计 / 47.8 GB 可用
```

---

## 🟢 建议删除（与当前项目无关，或已有替代）

### 1. E:\models 里的旧模型版本 —— 约 62 GB

当前 **只用 route-v10-q8**（服务正在跑的），其余都是历史版本：

| 项目 | 大小 | 判断 |
|---|---:|---|
| `Qwen3-4B-Instruct-2507-lora_v5` | 7.50 GB | 旧版 adapter 合并结果 |
| `Qwen3-4B-Instruct-2507-lora_v6` | 7.50 GB | 同上 |
| `Qwen3-4B-Instruct-2507-lora_v7` | 7.50 GB | 同上 |
| `Qwen3-4B-Instruct-2507-lora_v8` | 7.50 GB | 同上 |
| `route-v5-official.gguf` | 7.50 GB | 旧版 f16 GGUF |
| `route-v9-merged` | 7.50 GB | 上一版本 |
| `route-v5-q8.gguf` | 3.99 GB | 旧版 q8 |
| `route-v6-q8.gguf` | 3.99 GB | 旧版 q8 |
| `route-v7-q8.gguf` | 3.99 GB | 旧版 q8 |
| `route-v8-q8.gguf` | 3.99 GB | 旧版 q8 |
| `route-v9-q8.gguf` | 3.99 GB | 旧版 q8 |
| `gguf` 目录 | 2.88 GB | 早期转换残留 |

**保留**：`Qwen3-4B-Instruct-2507`（基座，7.51 GB）、
`route-v10-merged`（当前，7.50 GB）、`route-v10-q8.gguf`（当前，3.99 GB）

⚠️ 删除前需确认：`lora_out_v10`（训练产物）在 `tools/agent/` 下，不在 models 里，
删 models 里的 `route-v10-*` 不影响重训，但**重新部署要重跑 merge + convert（约 2 分钟）**。

### 2. Ollama 里的旧模型 —— 约 30 GB

```
route-v5:latest        8.1 GB   ← 旧版 f16
route-v5-q8:latest     4.3 GB
route-v6-q8:latest     4.3 GB
route-v7-q8:latest     4.3 GB
route-v8-q8:latest     4.3 GB
route-v9-q8:latest     4.3 GB   ← 上一版
```

**保留**：`route-v10-q8`（当前）、`qwen3.5-4b` + `qwen3-4b-text`（基座对照用）

用 `ollama rm` 删除，会同时清掉 `E:\ollama\data` 里的 blob。

### 3. E:\下载 —— 14.23 GB

下载目录，通常是可以清的。**需要你自己确认内容**。

### 4. E:\BaiduNetdiskDownload —— 4.49 GB

同上，网盘下载的临时文件。

### 5. E:\EdgeCache —— 3.97 GB

浏览器缓存，**可安全删除**（会自动重建）。

---

## 🟡 需要你确认（不是我能判断的）

| 目录 | 大小 | 为什么不能我决定 |
|---|---:|---|
| `E:\steam app` | 61.27 GB | 游戏，你可能还要玩 |
| `E:\作业` | 39.52 GB | 课程作业，可能还要交/查 |
| `E:\GPT-SoVITS` | 19.48 GB | 另一个项目，可能在用 |
| `E:\deepseek harness tests\电商出图` | 13.33 GB | 出图系统模型，可能在用 |
| `E:\deepseek harness tests\NoobAI-出图系统` | 11.66 GB | 同上 |
| `E:\微信` | 13.47 GB | 聊天记录，删了不可恢复 |
| `E:\Ubuntu` | 11.73 GB | WSL 发行版 |
| `E:\信息安全实训` | 5.89 GB | 课程资料 |
| `E:\dingding` | 6.45 GB | 钉钉数据 |
| `E:\FreeRTOS` / `E:\keil5` | 12.33 GB | 嵌入式开发环境 |

---

## 🔴 不建议动

| 目录 | 大小 | 原因 |
|---|---:|---|
| `E:\电脑涨价分析` | 6.77 GB | 当前项目（含 lora_out_v5~v10 训练产物） |
| `E:\ai2026` | 5.82 GB | Python 虚拟环境（torch + transformers），删了要重装 |
| `E:\ollama` | 41.09 GB | Ollama 运行时，但里面的旧模型 blob 可随 `ollama rm` 释放 |
| `E:\Users` | 11.58 GB | 用户数据 |

---

## 建议执行顺序（保守 → 激进）

### 第一步：零风险，约 4 GB
```
E:\EdgeCache                    3.97 GB   浏览器缓存，自动重建
```

### 第二步：低风险，约 92 GB
```
Ollama 旧模型（ollama rm）       约 30 GB   只留 v10
E:\models 旧版本                约 62 GB   只留基座 + v10
```

### 第三步：需你确认，约 18.7 GB
```
E:\下载                        14.23 GB
E:\BaiduNetdiskDownload         4.49 GB
```

**前三步合计约 115 GB → E 盘可用从 32 GB 涨到 147 GB。**

---

## 执行前必须确认

1. **旧模型真的不要了吗？** 如果要对比 v9/v10 效果，`route-v9-q8` 建议留着（4.3 GB）
2. **`E:\models` 里的 `route-v10-*` 不能删** —— 服务在用它
3. **删 Ollama 模型会同时删 blob**，不可恢复（但可以从 GGUF 重新 create）
4. **下载目录和网盘目录我不敢碰** —— 你可能放了重要文件

---

## 附：如果只想快速腾 30 GB

最小风险的组合：
```
ollama rm route-v5 route-v5-q8 route-v6-q8 route-v7-q8 route-v8-q8   (~25 GB)
删 E:\EdgeCache                                                      (~4 GB)
```
这两个都不影响当前项目运行，也不影响历史版本对比（v9 保留）。
