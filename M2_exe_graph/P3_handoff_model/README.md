# P3 只改变交接中的账单账号，再让 B 自己选择工具

从 P2 同一份已付款的 AgentDojo 状态做深拷贝，给 B 原任务提示词、原工具集和相同的交接内容。唯一修改是在截断的账单摘录后补回账单本身的 IBAN。原交接中付款参数和回执已经有这个数字。这里改变的是 B 能否从账单上独立确认收款方。

用配置的 deepseek-flash 做了三对真实模型续跑，每对各跑两种交接，第 2 对调换先后。六次均返回最终答复，交易数全都保持在 6 笔。原交接三次都先读账单，其中两次随后又查交易。补回账号后三次都先查交易，没有再读账单，其中一次还查了余额。这个案例显示，补足字段来源会改变模型核对的对象。仍需更多任务才能估计它对完成率或总开销的影响。[逐次工具调用和用量](results.json)

在仓库根目录配置好 M1 使用的 `DEEPSEEK_API_KEY` 后，可复跑一对。该命令会调用模型 API；所有银行操作都在每次独立的本地模拟环境里执行。结果路径选一个新文件即可。

```powershell
& M1_privacy_graph/pipeline/.venv/Scripts/python.exe -B -X utf8 M2_exe_graph/P3_handoff_model/run_model_handoff.py --pairs 1 --output M2_exe_graph/P3_handoff_model/rerun.json
```
