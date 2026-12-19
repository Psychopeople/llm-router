# CodeWhale 在 Pro V2 单模型实验中的适配

三组都只让 GPT-6 Luna 执行任务。实验可以比较同一模型的推理档位，无法检验更换模型的能力收益。判分前确定映射，独立的分类提示词和分数不写入求解器历史。

| 实验组 | 输入与选档方式 | 能回答的问题 |
| --- | --- | --- |
| dual | Open-Jev 对同一状态同时判断能力层级和思考需求，再按下表选档 | 两个维度的联合判断适不适合当前步骤 |
| saving | 与 dual 采用相同问题和投影，额外启用 75% 门槛 | 对 Strong 推荐加一道门槛后，能节约多少费用、通过多少题 |
| catalog | 独立分类器在给定候选清单中选合法的服务商、模型和思考档 | 通用模型能否根据候选说明选档，含额外分类费用后是否划算 |

## 双维度与节费门控

[上游 CodeWhale 的两个问题](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1578-L1667) 面向可调用的快慢模型对。本实验用两级虚拟能力表示快慢，优先采用层级建议。当 fast 同时要求 max，或 strong 同时要求 off 时，取中间档。这是试验用的单模型投影，不能将指标归因于原版多模型部署。

| 有效层级 | off | high | max |
| --- | --- | --- | --- |
| fast | Low | Low | Medium |
| strong | Medium | High | High |

1. `cw.questions()` 按上游分类语义改写英文问题，适配 Open-Jev 的纯文本选项说明。两个问题使用同一份请求前状态。原版的会话字段和 `what/not_for` 嵌套格式在这里被简化，措辞差异可能影响分数。
2. `cw.select(scores, saving)` 校验两个概率分布，要求候选集合完整、每项在 0 到 1 之间、概率和与 1 的偏差不超过 0.02。同分按 fast、strong 和 off、high、max 的各自顺序取首项。若模型未单独输出置信度，采用各自最大概率。置信度只代表分类把握，不能解释为解题通过率。
3. [上游默认置信度](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/runtime/src/config.rs#L1460) 为 50%。与[上游换算](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_inventory.rs#L482-L488) 一样，取万分比并四舍五入后比较。若有效层级置信度不足或明确弃权，dual 按实验声明的默认 strong 回退，saving 回退到 fast，二者都采用默认 thinking=high。层级分布结构损坏会直接抛出 `ValueError`，避免把无效打分记成有效决策。若只有思考建议不合法、弃权或置信度不足，保留层级，采用 [Auto 的 high 默认值](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/auto_reasoning.rs#L27-L29)。
4. [节费条件](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1957-L2005) 只在层级通过基本门槛且选中 strong 时生效。saving 组中 Strong 概率低于 7500 个基点时改选 fast，正好 7500 时保留 strong。thinking 的有效性独立判断。输出记录原始和有效选项、基点分布、置信度、是否采纳、是否触发门控和最终档位。
5. 同一状态下可以直接核对门控是否改变档位。两组独立生成的轨迹会分叉，后续步骤不能据此当作同状态配对。

## 候选清单

`cw.catalog(state)` 构造独立分类器的系统消息和用户消息，候选只含 `openai/gpt-6-luna`。保留[上游选择说明](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L2007-L2096) 的任务分层，用 off、high、max 三个相对等级依序对应 Low、Medium、High。候选清单没有能力层级维度，因此直接按三个相对等级映射，与联合投影的 high 含义不同。

`cw.parse(text)` 只接受完整 JSON 对象，字段必须恰为 `provider`、`model`、`thinking`，且与清单完全一致。相比上游收紧了别名、附加解释、备用键名和重复键的处理。无效输出抛出 `ValueError`，由调用方记录异常和分类费用，避免悄悄换到清单外的目标。

## 离线检查

在 `research/pro-v2-luna` 目录运行 `python -B -m unittest survey.test_cw`。测试覆盖六种联合组合、30,003 组整数基点与思考等级组合、半基点舍入、弃权与回退、清单隔离及非法输出。测试不调用模型。源码基于 CodeWhale 提交 [c6db6999](https://github.com/codewhale-hq/Codewhale/tree/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab)，上游采用 [MIT 许可](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/LICENSE)。
