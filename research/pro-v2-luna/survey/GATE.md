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

## 让原版 Rust 完成回退选择

只看分类器输出无法确定低置信度时最后会走哪个档。为此从锁定的 CodeWhale 源码构建了第二条检查路径。运行 `python -B -m survey.cw_native.dispatch_replay` 可以从原始归档重做，`survey.report --final` 也会执行。见 [Python 编译入口](cw_native/dispatch_replay.py)、[隔离库存与传输](cw_native/dispatch.rs) 和 [逐次结果](same_state.csv)。

| 检查 | 结果 |
|---|---|
| 只有 GPT-6 Luna，或同时列出 Luna 和三个档位别名 | 两个配置都不构成原版快慢候选对。无论开关如何，没有判别请求，原因为 NoFastSibling。 |
| 只列上游识别的强端、缺少配套快端 | 同样回退，两次均无判别请求。 |
| 清单内有上游能识别的一对名字 | 1,528 个真实双问答案各送一次开和关。3,056 次分派都与原实验投影相符。 |
| 层级建议 | 915 次采纳，613 次回退，主动拦截 0 次。 |
| 思考建议 | 101 次达到自己的置信度门槛。其中 87 次因层级建议未采纳而被舍弃，最终只采纳 14 次。其余 1,514 次使用 Auto 的默认设置 high。 |

**如何解读**　上游非交互分派仍需要模型对。原始 Auto 的 high 是思考建议，接入 Luna 后还要结合层级做映射。默认 high 叠加 Fast 对应执行 Low，叠加 Strong 对应执行 High。真实账单中看到的两组档位差异，不能直接归因于分类器学会了何时多思考。

**复核边界**　复用[原版清单测试](cw_native/CATALOG.md)的临时夹具，实际执行上游的 `runnable_active_pair`、`auto_route_via_router`、`decision_attempt_from_response`、`auto_route_declared_fallback`、`auto_route_from_classifier_attempt` 和 TUI 的 Auto 取值。仅为触发原生配对分支，正对照在内存中使用固定版本认识的 gpt-5.6 与 gpt-5.6-luna 名字作为标识。没有调用这两个模型，也没有把它们列为实测模型。传输桩每次只提供对应的历史答案。身份解析、可用性、凭据、计费和外部网络未在该夹具内实测。正式服务的 HTTP 兼容性另见 [System One](SYSTEMONE.md)。

`same_state.csv` 的 native_dual、native_saving 是原始 Rust 分派结果对应的层级。native_thinking 是 Auto 处理后的建议。qualified 表示思考建议单独过线，used 表示最终出现在原版分派回执中。13 次格式修复没有判别记录，不参与分母。合成正对照设置 Strong 概率 0.70 和独立置信度 0.90，可以触发主动拦截，验证该分支没有被绕过。
