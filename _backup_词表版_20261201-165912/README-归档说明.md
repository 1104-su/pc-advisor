# 归档：2026-12-01 架构重构

> 位置：`_backup_词表版_20261201-165912/`
> 状态：**只作对照，不参与运行**

---

## 这个目录是什么

2026-12-01 下午重构前的「正则词表版」完整快照。保留原因：重构幅度很大
（agent_pure.py 从 1397 行砍到约 890 行），留着方便对照「以前怎么写」，
以及万一要回滚。

## 里面有什么

| 文件 | 内容 |
|---|---|
| `agent_pure.py` | 重构前版本：`extract()` 正则猜意图 + `gather()` 预拼数据块 |
| `test_pure.py` | 对应的测试（测 extract/gather 的） |
| `快速上手清单.md` | 当时的文档 |
| `项目交接文档.md` | 当时的文档 |
| `待修bug清单.md` | 当时的文档 |

## 为什么废弃

用户原话：

> 「代码直出，又会把意图路由到已知代码上，问题很大。
>   我想要的是，代码能够快速把**模型挑选的内容**给格式化，
>   而不是准备好一个死的表格给列出来，而且动不动就路由到这里」

> 「**为什么还是看词表？模型不能去理解吗**」

> 「该把规则去掉就去掉，这就是我的设想，也是正常智能体的架构：
>   模型读对话历史理解、模型自己有上下文、只执行工具调用、格式化结果」

**词表架构的根本问题：永远补不完。**

实测：「告诉我**前五台**的优缺点」——词表里没有"前五台"这个说法，
brand 就丢了，系统回了惠普/东芝/华硕（用户明说要联想）。
类似的说法还有：这几台 / 头三个 / 其中的 / 上面那些 / 刚才那几个…

而模型拿到对话历史后，**全部理解正确**（实测 route-v10-q8）：

```
「告诉我前五台」      → search_models(keyword=联想, budget=8000, limit=5)
「这几台有什么短板」  → 沿用上一轮条件
「第二台和第三台比一下」→ 直接说出第二台是拯救者R9000P
```

## 现在的架构（替代方案）

```
用户说话
   ↓
模型读【对话历史】+ 这一句 → 自己决定查什么
   ↓ tool_calls
pure_tools.py：search_models / get_model / stats / list_parts / show_table
   ↓ 纯查询，返回紧凑 JSON（序号+名字+价格，不带 url）
模型挑第几台 → show_table(n=[1,3,5]) → 代码渲染表格
```

代码只做两件事：**查数据、把模型挑的内容格式化成表格。**

## 相关提交

- `2977bee` 及之前：词表架构的最后一个版本（本目录快照对应这里）
- 之后的提交：工具调用架构

## 怎么回滚（如果真需要）

```powershell
# 1) 停服务
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -match 'server\.py' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# 2) 拷回去
Copy-Item _backup_词表版_20261201-165912\agent_pure.py tools\agent\ -Force
Copy-Item _backup_词表版_20261201-165912\test_pure.py tools\agent\ -Force

# 3) 注意：pure_tools.py 是新架构加的，回滚后不会用到它，可以留着不影响
# 4) 重启服务验证
```

⚠️ 回滚后 `server.py` 里的 `history=_hist` / `session_id=_uid` 参数
老版 `answer()` 不认识，会 TypeError。要么一起回滚 `server.py`，
要么把这两个参数删掉。
