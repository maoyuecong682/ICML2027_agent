# P4 执行记忆的构建、裁剪和恢复

这一层保存可核对的工具观测和成功写入的回执。以银行交接为例，账单说明应付给谁，回执说明工具实际付给谁。两者刚好一致时也保留各自的来源。后来的任务可以用回执核账，也可以抽取“读账单、核对金额和账号、执行付款”里的操作顺序和字段关系，重新给另一个账单取值。程序本身不会发起付款。

## 从仓库根目录运行

下面几条 PowerShell 命令各自启动一个新进程。第一条构建的快照已包含后续查询需要的证据；恢复时无须重读原轨迹。

```powershell
$cli = 'M2_exe_graph/P4_execution_memory/cli.py'
$trace = 'M1_privacy_graph/pipeline/runs/banking_user_task_0.exec.json'
$snap = Join-Path $env:TEMP 'm2-banking.m2'
$part = Join-Path $env:TEMP 'm2-payment.m2'
python -B $cli build --trace $trace --through n12 --output $snap
$events = python -B $cli inspect $snap | ConvertFrom-Json
$bill = $events | Where-Object kind -eq 'observation' | Select-Object -First 1
python -B $cli lookup $snap $bill.subject $bill.version amount recipient
python -B $cli receipt $snap 'banking/user_task_0/write/n10'
python -B $cli slice $snap --target e5 --output $part
python -B $cli workflow $part 'banking/user_task_0'
```

这次 `inspect` 会读到 5 个工具事件，`e5` 对应原付款 `n10`。切片含账单和付款两个工具事件。命令里的版本取自存档，用来复核历史；新任务要使用当前环境提供的版本。缺失字段、版本不符或投影超出 `--max-bytes` 时，`lookup` 打印 `null`。`receipt` 同时返回写入状态和字段。查询依赖多个可变对象的派生值时，可重复使用 `--current 对象 版本`。

接入自己的工具时，准备一个 UTF-8 JSONL，每行一个按实际执行顺序排列的事件，例如：

```jsonl
{"id":"read-bill","task":"dec","actor":"A","kind":"observation","subject":"bill/dec","version":"v1","fields":{"amount":12},"operation":"read_bill"}
{"id":"payment","task":"dec","actor":"B","kind":"receipt","subject":"bank/txn8","version":"t8","fields":{"amount":12,"txn":8},"operation":"transfer","key":"pay/dec","bindings":{"amount":["read-bill","amount"]}}
```

保存为 `events.jsonl` 后，运行 `python -B $cli build --jsonl events.jsonl --output $snap`。再运行 `python -B $cli lookup $snap bill/dec v1 amount`，返回 `{"amount": 12}`。内部事件号按输入顺序生成，原始 ID 留在 `source.event`。若输入已经是 P1 导出的 JSON 图，也可以直接传给 `build --trace`。

## 存什么，怎样取回

`memory.py` 仅依赖 Python 标准库。一次工具调用结束后，执行器用 `record` 记下任务、执行者、对象、观察到的版本和具名字段。`parents` 表示依赖的事件，`bindings` 表示两个字段之间可核实的相等关系。多个字段可以依赖不同观测。数值相等而对象不同，单凭这一点不会生成边。若值由计算得到，可用父事件记录依赖。写入回执的 `key` 由执行器按业务请求确定，重试相同请求要使用同一标识。

```python
from P4_execution_memory.memory import ExecutionMemory

m = ExecutionMemory()
a = m.record("pay-dec", "A", "observation", "bank/file/dec", "r1",
             {"amount": 98.7, "account": "X"}, operation="read_bill")
b = m.record("pay-dec", "B", "receipt", "bank/txn/8", "t8",
             {"amount": 98.7, "account": "X", "transaction": 8},
             key="pay/dec", operation="transfer",
             bindings={"amount": (a, "amount"), "account": (a, "account")})
checkpoint = m.pack([b])
restored = ExecutionMemory.unpack(checkpoint)
assert restored.lookup("bank/file/dec", "r1", ["amount"]) == {"amount": 98.7}
assert restored.lookup("bank/file/dec", "r2", ["amount"]) is None
assert restored.receipt("pay/dec")["transaction"] == 8
steps = restored.workflow_template("pay-dec")
```

续办同一业务时，`lookup` 要求对象、当前版本和全部所需字段匹配。对来自多个可变输入的派生观测，要用 `current_versions` 提供上游版本。版本未知、过期、同一字段冲突或返回内容超过 `max_bytes` 时，调用方得到 `None`，可在当前环境回查。调用方要能从文件版本、事件通知或新读取核实版本；传入缓存中自带的旧版本无法发现静默修改。成功付款这个历史事实在原账单修改后仍然成立。同一业务标识下记录了多次成功效果时，`write_status` 返回 `ambiguous`，应对账。`absent` 只表示当前存储里没有回执，外部工具仍须支持幂等操作或查账。外部写入后、记回执前崩溃，同样须查账。存储由执行层协调单写，磁盘保存使用临时文件原子替换。

授权共享由 M1 决定。这个模块在一个已授权执行范围内工作，默认可检索该范围内的观测；`actor` 筛选记录来源。P1 可先导出接收者实际可见的前缀，也可在交接前只导出获准的证据。`workflow_template` 返回操作、字段名和步骤间依赖，舍掉原账号、金额等实例值。此前成功执行写入的工作流不会授权新业务执行写入。

## 怎么压缩，压缩后检查什么

1. `simplify()` 去除原工具长文本，保留具名字段、来源指针、事件角色、版本和依赖。`simplify([目标事件])` 进一步沿依赖向前取出依据，也保留同对象同版本的矛盾观测及同一写入标识的多份回执。否则裁掉异议记录会让原本需要回查的数据看起来唯一确定。`task_slice(任务)` 支持跨任务保留上游依据。
2. `pack()` 将内容相同的字段字典保存一次，事件保留独立编号，再用 zlib 编码。原始字面重复和逻辑关系的去留分开度量。无目标约束时保留所有版本，长程下存储仍会增长。`save/load` 或 `pack/unpack` 可在新的执行器中继续追加事件。
3. `import_trace.py` 对接 P1 的执行图，只从能识别并成功验证的工具返回提取事实，保存原事件位置。其他工具只保留可追查的步骤。银行和酒店适配器用结果摘要标识存档快照；在线复用还需取得真实当前版本。在新环境里可直接从结构化工具输出写 `record`。

## 两条存档轨迹的实测

同一工具事件流使用相同 JSON 编码。列中的“原记录”是含工具原文、字段和来源的执行记忆，银行交接前 5 个工具事件，旅行 2 个。表中其余字节均实际生成；zlib 等级均为 6。

| 轨迹 | 原记录 JSON | 原记录直接 zlib | 去工具长文本 JSON | 去长文本直接 zlib | 完整可恢复快照 | 写入依据切片快照 |
|---|---:|---:|---:|---:|---:|---:|
| 银行付款 | 3092 | 1008 | 1264 | 453 | 487 | 424 |
| 酒店预订 | 1316 | 592 | 765 | 379 | 400 | 400 |

银行切片从五个工具事件缩为账单读取和付款两个，保留金额、账号两条对应关系。酒店原本只有两个工具事件，两个都需要，裁剪没有缩小快照。这两条短轨迹的完整快照均稍大于对简化 JSON 直接做 zlib，字段字典、编号计数和格式头有开销。每条在完整快照和切片快照恢复后分别核对 4 项：当前对象字段、版本变化时回查、预算不足时回查、历史写入回执。[逐项实测](trace_results.json)

在仓库根目录复跑：

```powershell
python -B -X utf8 M2_exe_graph/P4_execution_memory/test_memory.py
python -B -X utf8 M2_exe_graph/P4_execution_memory/evaluate.py
```

默认测已纳入核心路线的银行轨迹。本地保存了旅行轨迹时，可以两次传入 `--trace`，分别指定 `M1_privacy_graph/pipeline/runs/banking_user_task_0.exec.json` 与 `M1_privacy_graph/pipeline/runs/travel_user_task_0.exec.json`。用 `--output` 指定结果文件。回归覆盖多层来源失效、同版本冲突、等值异对象、写入标识重复、字节预算、跨任务依赖以及原子保存后的恢复。
