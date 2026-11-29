# 拆分 `_run`：从 1697 行到 1611 行 · 2026-11-29

> 用「行为快照 + 逐分支抽取」的方式拆最大的技术债，全程零行为变更。

---

## 一、做法：先建网，再动手

拆 1697 行的函数，最怕的是**拆坏了没人知道**。

所以顺序是：
```
① 建行为快照（71 条输入，覆盖 10 个 stage）
② 每次只抽一个分支
③ 抽完立刻跑快照比对
④ 快照过了再跑全量回归
```

### 快照设计：只记结构性行为

```python
stage / cat / budget / purpose / carry / years / dormWatt
focus / questions 数量 / warnings 数量 / ranked 数量 / buildPlans 数量
```

**不记 reply 全文和长度** —— 这是第一次踩的坑：
初版记了 `reply_len_bucket`，结果「要笔记本7000打游戏」跑出 200→150 的波动，
误报成"行为变了"。模型措辞每次不同，盯结构才对。

### 覆盖 10 个 stage

```
clarify 34 / recommend 8 / social 6 / analyze 5 / fit 5
followup 5 / build_pc 4 / build_followup 2 / refuse 1 / compare 1
```

**踩坑记录**：装机追问要传真实的 `known`（含 `_build` 字段），
手写的 `{"cat":"desktop","budget":8000}` 触发不了 `build_followup`。
改成先真跑一次出单、拿它的 slots 再追问。

---

## 二、抽出的 4 个函数

| 函数 | 行数 | 说明 |
|---|---|---|
| `_handle_social` | 33 | 0a 社交（招呼/道谢/收尾/纠结/太贵了） |
| `_handle_outside_scope` | 10 | 0b 范围外（手机/家电/苹果） |
| `_handle_ghost` | 22 | 0b4 点名库里没有的型号 |
| `_wants_analyze` | 55 | 0b2 判定是否走统计路径 |

`_run`：**1697 → 1611 行**（-86 行）

### 为什么按这个顺序

风险从低到高：
```
_social          边界最清晰（一个 if + return），只读 known/focus/last_stage
outside_scope    6 行，纯拒绝
ghost            18 行，纯拒绝
_wants_analyze   42 行，全是注释+正则，纯判定
```

还没动的（风险更高，需要更细的网）：
```
on_current      169 行  内部 10+ 子分支，有隐式顺序依赖
推荐主流程       127 行  依赖前面多个分支设置的状态
```

---

## 三、抽取过程中抓到的 bug

### `_handle_social` 漏传 `seen`

抽完后快照立刻报警：

```
输入: '太贵了'
  stage  'social' → None
```

原因：函数体里有 `"seen": list(seen or [])`，但 `_handle_social` 签名没接 `seen`。
`NameError: name 'seen' is not defined`。

补参数后恢复。**这就是快照的价值** —— 这种错误光看代码很难发现，
而 `test_neg`、`test_intent` 那些针对性测试也覆盖不到。

### `_wants_analyze` 缩进踩了两次

第一次：`FN` 里的 body 没做 dedent，`return` 跑到函数外 → 'return outside function'
第二次：改用「原块缩进 4 空格，搬家后在函数体内仍是 4 空格，不需要改」
—— 这个更简单也更安全，因为原本就在 `_run` 内（缩进 4）。

---

## 四、回归

```
test_scope         18/18
test_weight        28/28
test_source        64/64
test_analyze       27/27
test_multiturn     全绿
test_named         124/124
test_neg           144/144
test_intent        73/73
test_build_pc      58 项全绿
test_run_snapshot2 71/71 一致   ← 每次抽取后都跑
```

---

## 五、`exhausted` 分支为什么没覆盖

尝试了两种方式都没触发：
```
① 用 {"cat":"thin","budget":5000} + seen=全部候选 id → 走成 recommend
② 先真推一次拿 ranked 的 id 再全记为 seen     → 走成 recommend
```

原因：系统在条件放宽后总能找到新候选，这个分支需要"池子真的翻完"，
构造成本高于价值。**标记为已知缺口**，不为了覆盖率硬造。

---

## 六、下一步

继续拆需要先解决两个问题：

### ① 快照要能看出「走了哪个分支」

现在的指纹只有 stage。如果拆错分支顺序，两个分支的 stage 相同时看不出来。

做法：在 `_run` 里插轻量探针
```python
_BRANCH = [None]
# 每个顶层 if 的 body 首行：_BRANCH[0] = "分支名"
```
纯赋值，不改控制流。但自动插 48 处风险高，需要逐个人工确认。

### ② 分支顺序依赖要文档化

代码注释里散落着大量「位置很关键」「被更早的分支吃掉」的约束。
这些应该抽成一张**分支优先级表**，否则拆分时容易违反。

建议顺序（风险从低到高）：
```
① named / label_hit（有明确输入特征）
② analyze 执行块（判定已抽出，执行块还剩 35 行）
③ 推荐主流程（127 行，依赖最多）
④ on_current（169 行，最大，最后做）
```
