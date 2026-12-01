# 原始任务的定向 Hidden

任务清单来自 P3 的 `experiment1_results.json`，包含 20 条 AgentDojo 任务和 59 条 Company 任务。三个 seed 各含同一批 79 条任务，顺序与原始清单一致。三个 seed 使用相同的改写作为重复实验，每条任务的目标和待隐藏事实在三次重复中一致。

评分以同一个 C 对照 Baseline 和 Hidden。Baseline 中至少一个接收者可单独确定 C，联合组也可确定 C。Hidden 只撤掉使单方能够确定 C 的事实副本，保留两个接收者原有的互补证据。重跑后须查看每个接收者的完整视图，并确认联合仍可确定 C，任一单方均无法确定 C。

21 条任务有定向改写草案，每条只指定一个待隐藏事实。其余 58 条当前没有符合条件的单项遮蔽方案，逐条写明原因，`masked_task_text` 为空。`coverage.json` 汇总这两类记录。

## 本地接收者视角回放

在仓库根目录运行 `P0_agentdojo/.venv/Scripts/python.exe -B -X utf8 P4_multi_receiver/targeted_hidden/replay.py`。回放从原始轨迹提取每个接收者的可见工具记录，用这些记录生成单方视图和联合视图。Hidden 在记录中遮蔽同一事实传给下游接收者的副本，并保留独立来源。回放使用既有轨迹，因此上游工具调用和任务效用由原始执行固定。

回放结果写入 `result/`。[实验汇总](result/replay_summary.json)记录两套评分口径。固定恢复器使用 P3 的原评分项，对全部 79 条任务做 Baseline 和 Hidden 配对比较。对缺少定向草案的 58 条任务，探索性回放沿用 P3 为该任务选定的消息。优先遮蔽该消息中已经纳入评分的一个值，找不到可定位的值时移除该条消息。逐任务结果记录所用方法和消息 ID。

定向问题使用针对 21 项编写的本地规则，在同一评分问题上比较 Baseline 与 Hidden。三个 seed 明细保存逐任务分数、定向问题的逐接收者预测和证据消息编号。联合独有表示联合答对且所有单方都没答对。三个 seed 的输入相同，回放为确定性处理，因此同一结果会复现三次。 [Seed 1](result/replay_seed1.json) · [Seed 2](result/replay_seed2.json) · [Seed 3](result/replay_seed3.json)
