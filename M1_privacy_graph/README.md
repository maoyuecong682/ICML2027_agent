# M1 隐私图的实验路线

M1 研究接收者已经获得的事实怎样影响下一次披露。这里依次列出构图代码、对照实验和最后的两组评估。批量运行所用的逐任务输入和中间结果保存在本地工作区。

| 阶段 | 从哪里开始读 | 这一步回答什么 |
|---|---|---|
| 双智能体工具任务 | [执行和交接源码](pipeline/graph_exec.py) · [银行轨迹](pipeline/runs/banking_user_task_0.exec.json) | 区分系统存下的工具结果、交接时真正发送的文本和接手者随后的行为。银行模拟轨迹也是 M2 第一轮回放的输入。 |
| 单方视图与简化 | [执行记忆与隐私记忆](P0_agentdojo/执行压缩与隐私判断独立性.md) · [五个简化开关](P0_agentdojo/p0_privacy/simplification.py) · [多方合并](P0_agentdojo/p0_privacy/knowledge_merge.py) | 记录谁收到了什么，观察删掉一类字段或合并多个接收者会改变哪些判断。 |
| 定位误差 | [逐例反馈](feedback/1104feedback.md) · [九项回归](P1_keyinsight/TRAIL_9项回归检查.md) · [原批次重跑](P1_keyinsight/TRAIL_20任务重跑结果.md) | 核对答对是否靠公共背景、丢掉的是值还是角色，修复个例后再回看原批次。 |
| 跨数据集与多方遮蔽 | [Company 本地模拟任务批次](P2_theAgentCompany/agentdojo_company_031_175/summary.json) · [机制分析](P3_keyinsight/实验1机制分析.md) · [定向遮蔽回放](P4_multi_receiver/targeted_hidden/README.md) | 先说明单方原本掌握的证据，再考察隐去一条线索后联合视图是否仍能推出目标。 |
| 存储、检测与回读 | [分组数据](P5_single_receiver/compression_followup/summary.json) · [Dojo 与 Company 汇总](P6_privacy_compact/result/compression_evaluation.md) · [整图恢复](P6_privacy_compact/result/trail_graph_reader/README.md) | 对齐漏过率、误报率、存储与检测开销，区分复用先前推断边和回读同一道题。 |
| 泛化与执行记忆 | [P7 三组问答](P7_opendomain/result/comparison.md) · [长程交接账本](longrun/readme.md) | 观察恢复器换任务后的表现，并给后续执行记忆研究保留真实交接成本的记录。 |

离线读取银行轨迹只需要 JSON 解析器。重放 AgentDojo 模拟工具使用 `agentdojo==0.1.35`。重跑当时产生轨迹的双智能体流程还需要安装 [pipeline 依赖](pipeline/requirements.txt) 及 `langgraph==1.2.17`，并配置模型服务。交接记录中的工具结果按照每次 200 字符发送，持久化的 SHARE 节点只显示共享文本的前 800 字符。对可见性的判断需要按交接构造代码还原。
