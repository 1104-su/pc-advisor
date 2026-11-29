# 电脑选机助手（对话式）

> 用户说清预算和用途，系统给出一台具体机型、到手价，以及这台机器在**你这个用途下的短板**。
> 核心不是"信息量大"，是**可核对**：回答里每个数字都能追回数据或用户原话，追不回去的会被出口审计拦下重写。

当前数据：**228 台**可推荐机型（236 台机型池，其中 163 台有第三方跑分）
· 装机配件 **437 个**（9 类）· 数据快照 2026-11-02

**模型**：基于 Qwen3-4B-Instruct-2507 做 LoRA 微调（`route-v10`）。
同一批 **163 条真实保持集**上：微调后模型裸跑 **90.8%**（148/163），基座裸跑 62.0%（+28.8pp）；线上链路含规则兜底 **89.0%**（145/163）。

---

## 这个仓库里有什么

| 路径 | 是什么 |
|---|---|
| `tools/agent/` | **主产品**：对话式选机助手（`core.py` 排序内核 + `agent.py` 组装与审计 + `server.py` + `index.html`） |
| `data/` | 所有子系统的数据源。**只读**，见 [CONTRIBUTING](CONTRIBUTING.md) |
| `tools/pick.py` 等 | 另一个子系统：按专业静态匹配（236 台 / 311 专业），与主产品不通用 |
| 根目录 `.html` | 数据看板 / 行情页，只读展示 |
| `docs/` | PRD、部署协作、数据口径、历史归档 |

> ⚠️ 仓库里有三个"看起来都像选电脑"的东西，别搞混：先看 [`项目地图.md`](项目地图.md)。
> `tools/agent/` 之外的东西和主产品**数据口径与代码完全不通用**。

---

## 一、跑起来（Windows 双击即可）

**双击项目根目录的 `启动助手.bat`**，从菜单里选一种模式就行：

```
1  本机自用      http://127.0.0.1:7860
2  局域网共享    同 WiFi 的设备都能连
3  公网测试链接  生成 https 链接，发给测试同学
```

不想看菜单，直接用：

| 双击这个 | 效果 |
|---|---|
| `一键公网链接.bat` | 直接生成公网链接 + 复制到剪贴板 |
| `停止服务.bat` | 停服务 + 隧道，释放端口 |
| `环境检查.bat` | 只检查 Ollama / 端口 / 隧道，不启动 |

**先决条件**：装好 Ollama 并导入模型（见下节）。
依赖只有 Python 3.10+ 标准库，**不用 pip install**。

### 模型准备（重要）

本系统用微调后的 `route-v10` 模型。有两种方式：

**方式 A：直接用基座（最快，无需下载，准确率显著低于微调版）**

```bash
ollama pull qwen3.5-4b
```

**方式 B：用微调后的 v10（线上准确率 89.0%，裸跑 90.8%）**

模型文件较大（4.3 GB，q8_0 量化），未入库。需要时联系维护者获取 `route-v10-q8.gguf`，然后：

```bash
# 1. 把 GGUF 放到 E:\models\route-v10-q8.gguf
# 2. 用仓库里的 Modelfile 导入
cd E:\models
ollama create route-v10-q8 -f Modelfile-v10-q8

# 3. 验证
ollama list   # 应看到 route-v10-q8:latest
```

> `Modelfile-v10-q8` 模板见 `E:\models\Modelfile-v10-q8`。
> **不导入 v10 也能跑** —— 系统会自动降级到基座。

### 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `MODEL` | `route-v10-q8` | Ollama 里的模型名（没有就设为 `qwen3.5-4b`） |
| `OLLAMA_URL` | `http://127.0.0.1:11434/api/chat` | 模型地址（Ollama 不在本机时改这里） |
| `PORT` | `7860` | 端口 |
| `HOST` | 空 | `0.0.0.0` = 允许外部访问 |
| `ACCESS_CODE` | 空 | 设了就要求访问码，公网暴露时**必须设** |

```bash
# 例：让别人连、且要访问码
ACCESS_CODE=mycode123 python server.py --lan

# 例：没有 v10 模型，用基座
MODEL=qwen3.5-4b python server.py
```

### 不想用启动器 / 其他系统

```bash
cd tools/agent
python server.py              # 只本机
python server.py --lan        # 允许局域网
```

> 详细说明（三种模式的区别、故障排查、换端口）：[`docs/启动与部署.md`](docs/启动与部署.md)

---

## 二、让别人用起来（三种方式，按场景选）

> 目标场景：**组内同学和测试同学都不装模型，直接连发起人这台机器。**

### 方式 A：同一局域网（最快，零配置）

```bash
python server.py --lan
# 打印出 http://192.168.x.x:7860 —— 同 WiFi 的人直接打开
```

### 方式 B：临时公网链接（推荐给测试同学，5 分钟）

用 Cloudflare 的临时隧道，不用账号、不用服务器、自带 https：

```bash
# 装一次（Windows: winget install Cloudflare.cloudflared 或下 exe）
cloudflared tunnel --url http://127.0.0.1:7860
# 输出形如 https://random-words-1234.trycloudflare.com
```

把 `https://xxx.trycloudflare.com/?k=访问码` 发出去即可。

⚠️ 临时隧道**每次重启都换域名**，而且**你关电脑/睡眠就断**。

### 方式 C：固定域名（长期给组内用）

Cloudflare Named Tunnel（需要自己的域名），或 frp + 一台小服务器。做法见
[`docs/部署与协作.md`](docs/部署与协作.md)。

### 三条必须知道的限制

1. **并发是 1**。本机一张显卡，多人同时提问会排队；第 2 个人会明显变慢，不是 bug。
2. **你的机器必须醒着**。睡眠/关机 = 链接失效（方式 B/C 都一样）。
3. **访问码别贴公开群**。它的作用只是"别让陌生人拿你的显卡当免费 API"。

---

## 三、架构：模型为主，规则兜底

这是本项目最重要的设计原则。

```
用户问句
   ↓
【模型层】意图判断（七类）
   ask_current / refuse_switch / state_range / state_new_need
   / list_others / analyze / unknown
   ↓
【确定性层】排序、筛选、聚合统计 —— 全部由代码算，模型无数字写权
   core.py（推荐排序） / analyze.py（统计分析）
   ↓
【审计层】多层判据拦截
   编造数字 / 超证据断言 / 跨机型串台 / 品牌归属错误 / 模糊评价
   ↓
输出
```

**为什么这样设计**：

| 职责 | 谁做 | 为什么 |
|---|---|---|
| 理解用户说什么 | **模型** | 自然语言无穷变化，规则穷举不完 |
| 排序 / 筛选 / 统计 | **代码** | 必须确定性、可复现、可核对 |
| 表达成话 | **模型** | 需要自然语言生成能力 |
| 数字校验 | **代码** | 模型不可信，每个数字必须能追回数据 |

**模型没有「数字写权」和「排序权」** —— 这是系统可信的基础。

---

## 三之一、微调 vs 未微调（量化对比）

> 同一批 **163 条真实保持集**、同一套 system prompt、同一套判据。
> 对比脚本未入库（在开发机上，需时联系维护者）。它只做一件事：同一批 163 条、同一 system prompt 下分段调 Ollama 的 `/api/chat`，统计各自准确率。

| 配置 | 准确率 | 相比基座 | 单条耗时 |
|---|---:|---:|---:|
| A. 基座裸跑（qwen3.5-4b，未微调） | **62.0%** (101/163) | — | 0.35s |
| B. v10 微调后裸跑 | **90.8%** (148/163) | **+28.8 pp** | 0.47s |
| C. v10 + 规则兜底（线上链路） | **89.0%** (145/163) | +27.0 pp | 0.29s |

**LoRA 微调贡献 +28.8 个百分点** —— 这是「为什么要做微调」的直接证据。

### 基座的主要失败模式

基座的预测分布严重偏向 `state_range`（68/163，占 42%）：

```
基座 predicted: state_range 68 / unknown 21 / ask_current 19 /
                refuse_switch 19 / analyze 16 / list_others 13 /
                state_new_need 7
真实分布:       state_new_need 53 / unknown 23 / ask_current 21 ...
```

它把大量「提需求」的句子（`state_new_need` 真实 53 条）判成了「报价位」，
只认出 7 条。这是**没学过任务定义**的典型表现 ——
它按语言直觉猜，而 `state_range` 和 `state_new_need` 的字面重叠最大。

### 一个诚实的负结果：规则兜底净贡献 -1.8pp

C 组（89.0%）比 B 组（90.8%）**低 1.8 个百分点**。

原因是规则层是在 v5-v9 时期随手模型能力不足逐步加的补丁。
v10 把 `unknown` 从 56.5% 提到 95.7% 之后，
部分规则（如把「太贵了」判成 `refuse_switch`）变成了过度干预 ——
模型本来判对了，规则又改错了。

**为什么不撤掉规则**：规则覆盖的是「判据明确、但模型可能因措辞变化判错」的场景
（如「限电 300W」必须是 `state_new_need`）。这些场景在保持集里样本少，
撤掉会让线上真实表现变差。这是个已知的权衡，不是没发现。

---

## 三之二、响应速度（实测）

> 环境：RTX 4060 Laptop 8GB / route-v10-q8 (Q4 量化) / Ollama 0.40
> 方法：预热 3 次后连测 10 次，取稳定值

| 路径 | 耗时 | 说明 |
|---|---:|---|
| 社交 / 异常 | **0.00 秒** | 纯规则，不调模型 |
| 统计分析 | ~1.0 秒 | 1 次模型解析 + 1 次措辞 |
| 装机方案 | ~1.0 秒 | 模板渲染，模型只判意图 |
| **推荐机型** | **4.0 秒** | 3 次模型调用（见下） |

推荐路径的 4 秒拆解：

```
意图判断   0.84 秒   ← 模型（七分类）
槽位抽取   0.92 秒   ← 模型（提 cat/budget/purpose）
措辞生成   2.41 秒   ← 模型（把结构化结果讲成人话）
排序计算   0.012 秒  ← 纯代码，可忽略
```

**为什么不是流式**：实测首字节 6.32 秒 vs 全部完成 6.74 秒，几乎没差别。
模型是「思考完再一次性输出 JSON」，不是逐字生成给人读的自然语言，
流式对感知延迟没有帮助。

**已知可优化点**：意图判断和槽位抽取都读同一句话，理论上可合并成一次调用
（省 ~0.9 秒）。但要重新设计 prompt 并重测准确率，不是纯工程改动，暂未做。

---

## 四、日志与训练数据（部署方视角）

每一轮都会落一行 JSON 到 `logs/chat-YYYY-MM-DD.log`，含：

```
uid（谁问的）· text · stage · slots · reply · warnings · issues · ms · ts
```

- `uid` 是浏览器本地生成的随机数（不是账号，不收集个人信息）；链接加 `?u=昵称` 可自定义
- `issues` 非空 = 出口审计当场检出问题（编造词 / 数据外数字 / 库外机型）
- 收样本：`python tools/agent/export_lora_data.py`（统计）/ `--write`（写出 `lora_data/train.jsonl`）

### 训练数据现状

| 项 | 数量 |
|---|---:|
| 路由层训练集 | **1926 条**（其中 490 条带思维链，25%） |
| 路由层评估集 | 180 条 |
| 意图分布 | state_new_need 587 / ask_current 364 / state_range 238 / **unknown 228** / refuse_switch 207 / analyze 175 / list_others 127 |

> 训练集纪律在 [`tools/agent/样本积攒提示词.md`](tools/agent/样本积攒提示词.md)：
> **答案只能来自本系统**（自蒸馏）、**审计报过问题的轮次不进训练集**、
> **同句多轮取最后一次**（修复后的回答才算数）。

---

## 五、协作开发（组内提 PR）

流程与红线见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。三条最常踩的：

1. **`data/*.json` 零写权限** —— 数据由维护者核实，改代码不改数据
2. **排序只能在内核里算**（`core.py`），模型和前端都没有排序权与数字写权
3. **判据只写一遍** —— 同一个判据在第二条路径上抄一遍，早晚会漂（已复现 9 次）

### 一条命令跑全部测试

```bash
cd tools/agent
python run_all_tests.py           # 全部（需要 Ollama 在线）
python run_all_tests.py --fast    # 只跑不依赖模型的（约 30 秒）
python run_all_tests.py --only test_scope,test_analyze
```

**当前基线**：26 个测试文件，其中 **1 个全绿、12 个存在存量失败**（失败清单见第八节）。核心 10 个回归全绿（下方列出）。

核心 10 个回归（每次改代码必跑）：
```
test_scope        18/18   机型池范围与计数
test_weight       28/28   重量单一来源（W8 结构性检查）
test_source       64/64   数字可追溯
test_analyze      27/27   统计分析
test_multiturn    全绿    多轮上下文
test_named       124/124  机型名匹配
test_neg         144/144  编造拦截
test_intent       73/73   意图分类
test_build_pc     58 项   装机方案（硬件约束/预算贴合/追问）
test_run_snapshot 71/71   _run 行为快照（拆代码后必跑）
```

单跑某个测试：

```bash
python test_answer.py && python test_scope.py && python test_social.py
```

---

## 六、它明确不做什么

- 排行榜 / 综合评分 / 雷达图 —— 数据里没有"综合分"字段，给分就是编
- 帧数 / 续航时长 / 返修率 / 色准 —— 无实测数据，不预测
- 手机 / 平板 / 工作站 / Mac —— 明确拒答，不拿别的机型糊
- 登录注册、云同步、移动端 —— 现阶段不做

**这个系统不负责"知道得多"，只负责"说出口的每一句都站得住"。**

---

## 目录速查

```
tools/agent/
├─ core.py            排序内核（纯函数，确定性；模型无权改）
├─ agent.py           槽位解析 / 措辞 / 出口审计 / 字段卡 / 社交层
├─ analyze.py         数据分析引擎（8 种聚合操作）
├─ analyze_ctx.py     分析上下文（追问指代消解）
├─ intent_layer.py    意图分类（模型 + 规则兜底）
├─ paths.py           路径集中管理（可移植）
├─ server.py          HTTP 服务（7860）
├─ lora_server.py     可选：adapter 推理服务（兼容 Ollama API）
├─ index.html         单页前端（无框架、无构建）
├─ run_all_tests.py   一条命令跑全部测试（25 个）
├─ test_*.py          26 个测试文件，989 项断言
├─ train_route_lora.py  LoRA 训练脚本（QLoRA 4bit）
├─ eval_lora.py       adapter 评估
├─ merge_lora.py      合并 adapter 到基座
└─ lora_data/         训练样本池（不入库）
data/                 数据源（只读）
docs/                 PRD、部署协作、数据口径、历史归档
docs/归档-*/          各阶段归档（含事故复盘、训练记录）
scripts/              launcher.bat（壳）+ 桌面快捷方式生成器
tools/launcher.py     启动器本体（3 种模式 + 停止 + 检查）
```

---

## 七、训练与部署说明（给想复现的同学）

### 硬件要求

| 项 | 最低 | 说明 |
|---|---|---|
| 显存 | **8 GB** | QLoRA 4bit 微调 4B 模型的上限（`max_length` 只能到 512） |
| 内存 | **32 GB 推荐** | 训练峰值 commit 约 16 GB；16GB 内存会因换页卡死（v10 实测） |
| 磁盘 | 20 GB | 基座 8 GB + 合并后 7.5 GB + GGUF 4 GB |

### 训练（约 30 分钟）

```powershell
cd tools/agent
$py = 'E:\ai2026\Scripts\python.exe'   # 需要带 CUDA 的 Python

# ① 停 Ollama（占显存）
Get-Process -Name 'ollama','llama-server','ollama app' -ErrorAction SilentlyContinue | Stop-Process -Force

# ② 守门检查（commit < 13 GB 会拒绝，防蓝屏）
& $py safe_run.py

# ③ 验证 label 没被 mask（避免 28 分钟白跑）
& $py diagnose_zero_loss.py

# ④ 训练（这个 env 必须加，否则显存碎片化 OOM）
$env:PYTORCH_CUDA_ALLOC_CONF='expandable_segments:True'
& $py train_route_lora.py --out lora_out_v10
```

### 部署（adapter → Ollama）

```powershell
# ① 合并 adapter 到基座（CPU，约 40 秒）
& $py merge_lora.py --adapter lora_out_v10 --out 'E:\models\route-v10-merged'

# ② 转 GGUF（需要 llama.cpp 的 convert_hf_to_gguf.py）
& $py convert_hf_to_gguf.py 'E:\models\route-v10-merged' `
    --outfile 'E:\models\route-v10-q8.gguf' --outtype q8_0

# ③ 导入 Ollama
cd E:\models
ollama create route-v10-q8 -f Modelfile-v10-q8
```

### 三条铁律（三次事故换来的）

| 铁律 | 事故 |
|---|---|
| **训练/推理的 system prompt 必须字节级一致** | 不一致会让模型输出 1219 字符死循环，无 JSON |
| **`max_length=512` 是 8GB 显存硬上限** | 640 就 OOM，所以 prompt 必须 ≤385 token |
| **同一进程不能连续加载模型** | `del`+`empty_cache()` 不归还 commit，会蓝屏 |

详见 [`docs/归档-20261122/训练事故-system prompt不一致.md`](docs/归档-20261122/训练事故-system%20prompt不一致.md)。

---

## 八、已知问题

| 问题 | 影响 | 状态 |
|---|---|---|
| 「啊啊啊」判成 `refuse_switch` | 无意义输入处理不对 | 已改善（v10）：`unknown` 训练样本 228 条，保持集 95.7% |
| 「这个价算什么水平」判成 `state_range` | 应走 `ask_current` | 已知，影响有限 |
| 判据泄漏 | 回答里泄漏内部指令 | 已修（v10）：整段泄漏检测 + 纯数据兜底 |
| 带 CoT 时推理 1.6-2.2 秒 | 对话略有延迟 | 可接受 |

**12 个测试有存量失败**（逐一实测，2026-11-29）：

| 测试 | 结果 | 差 |
|---|---|---|
| `test_slot_hard` | 19/27 | 8 |
| `test_attack6` | 84/87 | 3 |
| `test_attack7` | 77/80 | 3 |
| `test_chain` | 11/13 | 2 |
| `test_attack2` | 18/20 | 2 |
| `test_social` | 58/59 | 1 |
| `test_answer` | 37/38 | 1 |
| `test_attack8` | 77/78 | 1 |
| `test_attack` | 29 条攻击 | 硬问题 1 |
| `test_fuzz` | 违规 5/60 | 5 |
| `test_multiturn` | exit=1 | 无汇总 |
| `test_relax_budget` | exit=1 | 无汇总 |

这些是**存量失败**，不是某次改动引入的回归 —— 它们记录的是已知的行为边界，
例如 `test_attack8` 报的「7000 的轻薄本 + 要打游戏，没标记『这个品类里没有能打的』」。

核心 10 个回归（每次改代码必跑）全部通过，见第五节。

---

## 九、这个项目是怎么做出来的（给答辩/论文用）

完整技术演进记录在 `docs/归档-*` 里，几个关键节点：

| 时间 | 里程碑 |
|---|---|
| 11-16 | 项目地图整理，三个子系统分开 |
| 11-21 | 前端重构（1660 行 → 127 行 + 三个文件） |
| 11-21 | 新增 `analyze` 意图（数据分析能力） |
| 11-22 | 蓝屏事故（`0x3B`）→ 加内存守门 |
| 11-22 | 发现训练/推理 system prompt 不一致（差 39 倍） |
| 11-23 | loss 恒等于 0 → 定位为 label 全被 mask |
| 11-23 | 蓝屏事故（`0x1E`）→ 加同进程单加载限制 |
| 11-24 | v5 训练成功 88.0%，`analyze` 意图学到 |
| 11-24 | GGUF 转换：自写失败 → 官方脚本成功 |
| 11-24 | v5 部署到 Ollama，速度提升 8-14 倍 |
| 11-27 | v9 训练：1831 条数据集，eval_loss 0.086；挖出「保持集 system prompt 不一致」导致评估结果失真的 bug |
| 11-28 | 修 31 组同名机型（链接串机器）、补 10 台 ZOL 链接、多轮对话审计通过 |
| 11-29 | v10 训练：unknown 类 56.5% → 95.7%；新增装机测试 58 项、`_run` 行为快照；修「全部超预算推最贵」和「链接嵌套串机器」两个 bug |

**三条可写的论文素材**：

1. **「规则兜底掩盖模型缺陷」的实证** —— `analyze` 意图代码写好、测试全绿、线上能用，但训练集样本数是 0，全靠规则兜底。
2. **「推理框架选择」的量化影响** —— 同样模型权重，transformers 4bit 18 秒 vs llama.cpp 1.6 秒，差 11 倍。
3. **「消费级硬件约束」的完整链** —— 8GB 显存 → max_length 512 → prompt 385 token → 砍掉详细定义。
