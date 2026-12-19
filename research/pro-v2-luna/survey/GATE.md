# 为什么 CodeWhale 的 75% 节费门槛可能没有独立作用

结论只针对本次 CodeWhale 原生 Rust 逻辑与冻结 Open-Jev 二选一输出的组合。不能外推到使用其他置信度定义的服务。

设模型为 Strong 给出的选择概率是 p，且 Strong 排第一。Open-Jev 的 `jev/api.py::format_response` 通过 `jev/metrics.py::choice_confidence` 计算选择置信度。对两个选项，该值为 (p − 0.5) / (1 − 0.5)，即 2p − 1。它描述选择分布的集中程度，不代表修复成功率。

[CodeWhale 的原始判定逻辑](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1961-L1998) 同时要求以下条件成立，才会记录主动拦截。

1. 层级建议已经采纳。置信度四舍五入到基点后至少 5,000，且没有弃权。
2. 选择为 Strong，其概率四舍五入到基点后低于 7,500，且开启节费。

第一条要求 p 至少约 0.749975，第二条要求 p 小于 0.74995。两者不重叠。在精确边界处浮点取整可能改变一侧是否入选，仍没有交集。举例，p 等于 0.70 时，置信度只有 0.40。两组都无法采纳这次层级建议。普通组默认 Strong，节费组默认 Fast，因此它们仍可能走不同的执行档。

## 直接验证

运行 `python -B -m survey.gate`。它在判别节点调用当次 Open-Jev 的 format_response 和正式部署的 cw-native，不运行主模型，不写历史反馈。程序和版本指纹在 [gate.py](gate.py) 及 [gate.json](gate.json)。

| 输入 | 比较点 | 原版 Rust 主动拦截 |
|---|---:|---:|
| 原 Open-Jev 格式化，0 到 1 每次递增 0.0001 | 10,001 | 0 |
| 原 Open-Jev 格式化，0.7499 到 0.7501 每次递增 0.000001 | 201 | 0 |
| 正对照，固定独立置信度 0.9，0 到 1 每次递增 0.0001 | 10,001 | 2,499 |

正对照验证原版拦截分支确实存在。它只用合成输入，未参与正式实验。真实结果中应分别看 `accepted`、`saving_gate` 以及默认档回退次数。即使两组总费用有很大差异，也不能将差额直接解释为阈值收益。
