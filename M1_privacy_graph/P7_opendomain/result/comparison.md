# P7 三个数据集的问答结果

Dojo 和 Company 报告逐题准确率，括号里是正例命中数。WebQuestionsSP 报告首个答案命中率（Hits@1）。

| 模型训练来源 | Dojo（652 个正例） | Company（787 个正例） | WebQuestionsSP（1,628 题） |
|---|---:|---:|---:|
| P7 隐私任务 2 折 | 85.24%（440） | 83.24%（640） | 0.64% |
| P7 隐私任务 5 折 | 89.42%（500） | 84.95%（655） | 0.27% |
| P7 隐私任务 10 折 | 90.18%（511） | 83.81%（645） | 0.66% |
| P7 仅在 WebQuestionsSP 训练 | 56.13%（22） | 11.40%（10） | 24.08% |
| 作者发布的 WebQuestionsSP 权重 | 未取得 | 未取得 | 未取得 |

隐私模型每折训练 4 轮，按任务族隔离。Dojo 与 Company 在各自留出题上合并计分。每折模型另答同一份 WebQuestionsSP 测试集，上表为各折 Hits@1 的均值。三种分折的候选和参考标签逐题相同。

WebQuestionsSP 使用 RoG 公开预处理版；输入为问题及其图谱，把三元组标签写成文本。仅 WebQuestionsSP 训练的一行使用 2,826 道训练题，并分别在三套数据上冻结评测。该行是本地 P7 训练的模型。作者原始权重的 CMU 主机未解析，旧版 Google Drive 公开地址也未取得文件。

[WebQuestionsSP 数据](https://huggingface.co/datasets/rmanluo/RoG-webqsp) · [作者仓库](https://github.com/haitian-sun/GraftNet)
