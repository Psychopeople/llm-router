# CodeWhale 清单路由的离线对照

**结论**　实验可以称为「CodeWhale 原版清单提示与解析，单模型逐请求适配」。只有一个候选时，配置可用的上游 Chat 分类器仍会运行。正式实验增加了工具返回后的分类次数，改变了档位含义，分类器的结束原因仅写入回执，未用于拒绝不完整响应。这些差异会影响成本和选档。下面列出的是合成输入验证的行为，无法据此推断正式实验的异常率和通过率。

上游锁定 [CodeWhale c6db6999fe5a516ddb2d6a38f6fdc50e032985ab](https://github.com/codewhale-hq/Codewhale/tree/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab)。对照侧为本仓库 [routing.py](../routing.py) 的 `259b0f1` 以及 [cw_native](README.md) 的 `195cd43`。所有上游代码定位均指向同一版本。

## 何时调用分类器

| 问题 | 上游行为 | 本轮实验 |
| --- | --- | --- |
| 谁触发 | [TUI 发起一轮交互](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/tui/src/tui/ui/dispatch.rs#L949-L954) 并将开关传给 [本轮路由计划](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/turn_route_plan.rs#L128-L175)。[CLI 在模型为 auto 时按输入提示选路](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/app-server/src/exec_agent.rs#L3075-L3115)。这两条路径均在外层选路，工具循环内没有重复调用相同的选路入口。 | `Survey.decide` 在开局和工具返回后的下一次普通请求前调用，格式重试沿用上一档。一个合成用户轮次含两批工具返回和一次格式重试，实测触发三次分类。 |
| 单候选是否启用 | [有配置且有可用凭据](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_inventory.rs#L872-L889) 才能通过 [可用性检查](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L814-L840)。[分支判断](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L875-L940) 只对 Decision 检查快慢对。在仅有一个可用 Luna 的模拟库存下，Chat 调用一次，Decision 以 `NoFastSibling` 回退、调用零次。 | [main.rs](main.rs) 显式登记一个可用的 `openai/gpt-6-luna`，关闭跨服务商和清单节费。用专用网关执行。上游[内置 OpenAI Chat 工具模型菜单](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/docs/PROVIDERS.md#L1063) 未提供这一候选。 |
| 分类器自身是否思考 | [请求构造](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1446-L1482) 默认请求 `off`，可由 `router_thinking` 覆盖。禁用流式输出，不给工具，输出上限取自客户端。兼容 [Chat 映射](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/chat.rs#L1157-L1225) 可发送 `none`，通用 [Responses 映射](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/responses.rs#L1608-L1617) 把 `off` 映射成 `low`。 | `catalog` 给实验网关传 `model="none"` 和 `max_completion_tokens=512`，这些参数仅用于独立分类请求。未验证物理推理 Token 数。 |
| 求解器选哪档 | [原版清单提示](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L2007-L2032) 把 `off` 留给无需工具的简单答复，建议一般推理用 `high`，编码、调试、多文件、多工具等任务用 `max`。 | [单模型投影](__init__.py) 把上述三项依次映射成 Low、Medium、High。分类器自身请求的 `off` 和它给求解器推荐的 `off` 是两个独立值。 |

## 无效输出、未给档位和不支持的档位

以下回退假设 Auto 选模、Auto 思考、分类器可用且关闭节费。上游处理完成的分类响应时会[先保留用量并检查是否完整](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1373-L1400)，再[校验候选和解析档位](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L2056-L2096)。分类失败时选择[声明的默认模型](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1110-L1171) 和 [Auto 默认 High](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/auto_reasoning.rs#L22-L29)。这里的 High 映射到实验 Medium。

| 分类器输出 | 原版实际路径 | 当前实验适配 |
| --- | --- | --- |
| 无可解析 JSON、缺服务商或模型、模型不在清单 | `InvalidAnswer`，回退默认模型和 High，保留本次分类记录 | `reason=invalid_catalog`，Medium，回执仍在 |
| 候选有效，未给任何档位键，或 `thinking` 为未知、空值、数字 | 模型被接受，档位为 `None`，无分类失败标记。[TUI 的 Auto](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/turn_route_plan.rs#L277-L302) 补 High，[CLI 合并偏好](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L647-L670) 可保留未指定。显式固定偏好优先。 | `reason=cw_catalog`，`thinking=null`，Medium。统计时要与无效 JSON 分开 |
| 档位可识别，但超出提示中的三项 | 解析器能识别 `mid`、`none`、`minimal`、`xhigh` 等。兼容 Chat 还可按目标能力就近调整，等距选高。用[打包的 Luna 能力表](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/config/assets/models_dev.bundled.json#L4339-L4360) 测得 `minimal` 调到 `low`。 | 按三档映射处理。例如 `minimal` 取 Low，`xhigh` 取 High。实际网关支持的全部档位未在此探测 |
| JSON 完整且建议 `max`，但结束原因是 `length` | 按[不完整响应](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/models/src/lib.rs#L178-L207) 拒绝，`InvalidAnswer`，默认模型和 High，保留用量 | `routing.py` 第 98–110 行仅解析正文，接受建议并执行 High，`catalog_receipt.finish` 记录 `length`。若按上游规则投影会得到 Medium |

解读正式结果时应单列分类器请求数和费用，按 `catalog_receipt.finish`、`reason`、`thinking` 核对异常。即使拒绝了分类建议，该次分类器用量也应计入成本。离线测试没有读取正式回执或更改现有策略。

## 离线复现

从 `research/pro-v2-luna` 执行。要求本地已按 [构建说明](README.md) 准备好 `local/survey05/Codewhale.tar.gz`、release 二进制、同一编译器构建的 `deps` 和 Python 3.11+。可以用 `CW_NATIVE_BIN`、`CW_TEST_DEPS`、`CW_TEST_RUSTC` 指定路径。

```bash
python -B -m unittest -v survey.cw_native.test_catalog_contract
```

本地 Rust 1.90.0 验证通过 4 个 Python 测试，其中 1 个编译并执行 6 个 Rust 用例，未跳过。缺少归档、二进制或编译器导致的 `skipped` 不算通过。

- [test_catalog_contract.py](test_catalog_contract.py) 校验锁定文件哈希，检查外层调用位置。在临时目录中拼装原版调度、请求构造、响应判断、回退、偏好合并和服务商映射代码，调用本地 `rustc --test`。外层触发位置采用静态核对。
- [catalog_contract.rs](catalog_contract.rs) 模拟库存、凭据存在性、传输和一条用量记录。只取 OpenAI 对应的候选分支，保留相关原始函数或代码块。只检查记录是否保留，不验证具体价格。没有启动完整的 CodeWhale 客户端。
- 实验侧直接调用现有 `Survey.decide` 和 `catalog`，分别替换分类器和 HTTP 传输，用合成消息验证调用次数与适配器行为。测试不会连接服务器、调用远程模型或运行 SWE-bench 题目。
