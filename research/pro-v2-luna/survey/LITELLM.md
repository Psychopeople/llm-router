# LiteLLM 的调用边界

正式环境保留 mini-SWE-agent 安装的 [LiteLLM 1.113.2](https://pypi.org/project/litellm/1.113.2/)。[复核脚本](lite_boundary.py) 在导入后校验版本及四个文件的完整 SHA-256。与工作区 [LiteLLM ee40830d](https://github.com/BerriAI/litellm/tree/ee40830dd8847dc02e1623ba84104f564d4eadd5/litellm) 统一换行后比较，`jev_classifier.py` 相同，`router.py` 和 `complexity_router.py` 有差异。实验依赖安装版本。

| 组 | 调用的上游源码 | 由实验框架提供 |
|---|---|---|
| 复杂度 | [Complexity](native_adapters.py) 调用 `ComplexityRouter.aclassify` 和 `get_model_for_tier`，保留 Jev 四选一问题、响应类型和分档。若进入意外的回退分支即中止检查。 | 本地 Open-Jev 客户端和可见状态摘要。SIMPLE、MEDIUM、COMPLEX、REASONING 依次用 Low、Medium、High、High。 |
| 模型别名 | [aliases](routing.py) 让原生 `litellm.Router` 注册三个逻辑模型，再读回别名对应的上游模型与推理强度。 | 实验 004 的 Session Policy 做决策。执行主请求走统一网关及缓存策略。别名只负责映射，无法单独解释与 Session Policy 之间的通过率差异。 |

## 实际 HTTP 边界检查

从 `research/pro-v2-luna` 运行 `python -B -m survey.lite_boundary 1`。数字为已部署工作机。脚本通过 SSH 将本文件送入单独进程。该进程忽略外部密钥、禁止连接非本机地址，仅使用随机端口的本地假服务与合成输入，正式网关、Jev 服务和判分均不参与。未给真实任务添加请求。

2026-12-20 在 llm-router-1、llm-router-2 分别运行一次，两台均通过以下检查。

- 直接执行原版 `Router.acompletion`，按 Low、High、Medium、Low、Medium、High、Low 切换。假服务逐次核对 7/7 个 HTTP 请求。模型名都是 `gpt-6-luna`，三档值正确，system、user 消息完全一致。正式路径没有替换为这个额外的转发层。
- 向实际复杂度路由器注入四个确定性的判别结果，4/4 个层级和别名映射符合预期。判别问题指纹为 `10f87fadeaa568a3d95f7727ba32bf3a7b1a986dc43928fb9af481ad3e4f6d98`。
- 一次格式重试沿用 Medium，判别次数为 0。

这些检查验证参数能否到达 HTTP 请求，并未测量上游推理 Token、前缀缓存命中或解题效果。真实请求另由 [audit.py](audit.py) 对账。

## 真实工具历史和两种 HTTP 格式

普通消息的合成检查无法覆盖带工具的请求。在冻结的 LiteLLM 1.113.2 环境中增加[真实轨迹对照](lite_trace.py)，并固定 `responses/bridge_check.py` 的摘要。运行 `python -B -m survey.lite_trace`，也可以通过 `python -B -m survey.lite_trace 1 --limit 1` 在 1 号机各取一个已结束的别名和复杂度会话。有限抽查不写正式凭据。

复核进程使用 mini-SWE-agent 2.4.6 的 `_prepare_messages_for_api` 和 `_query`。在每个真实模型请求之前截取可见历史，用实际 bash 工具定义、16,384 输出上限，分别走三条本机路径。进程禁用付费凭据，网络只允许连接自己的临时服务端口，工具不会执行。原始题目、工具输出及模型文本不离开原节点。

| 路径 | 本机接收格式 | 逐次核对 |
| --- | --- | --- |
| `litellm.completion` 直接使用 Luna 和明确的思考档 | Responses | 目标模型、reasoning.effort、max_output_tokens |
| `Router.acompletion` 选择实验别名 | Responses | 与前一条对照请求体，允许缺省 stream 与显式 false 等效 |
| 传给统一网关的逻辑档位名，OpenAI 兼容传输 | Chat Completions | model 为 low、medium 或 high，max_completion_tokens 不变，档位由网关解析 |

将两种格式按原顺序展开为角色和文本、每次函数调用的 ID、名字和参数、每条返回的 ID 和内容。忽略表示层的空 assistant 文本项，比较全部可见事件和 bash 工具定义。最终把每个请求绑定至同一 session、题号、步骤、尝试、实际档位及[原始轨迹回放](replay.csv)的哈希。各条检查见[传输复核表](lite_transport.csv)。

这三条路径只验证本机组装的请求。实际正式运行只采用第三条，并由统一网关维护缓存更新和计费。三种本机请求不能算作三轮模型测试。

## 显式档位与别名冲突

用 [lite_precedence.py](lite_precedence.py) 在 0、1、2、4 号机复核原版 `Router.acompletion` 的参数优先级。从实验目录执行 `python -B -m survey.lite_precedence`，无需访问外部模型。每台机器在 Chat Completions 和携带工具的 Responses 两种路径上，各对三个别名连续发送五次，依次省略显式值、指定 Low、Medium、High、再次省略。每个独立进程先验证 1.113.2 的源码摘要、模板和实际 `worker05.base.setup()` 的配置。每次只允许访问本进程的随机本机端口。

| 调用方参数 | 次数 | 本机 HTTP 服务实际收到 |
| --- | ---: | --- |
| 省略（包括显式调用后的再次省略） | 48 | 48 次按当前别名。上一次显式值未延续。 |
| 与别名一致 | 24 | 24 次一致。 |
| 与别名冲突 | 48 | 48 次按调用方指定的档位。 |

共 120 次，每种接口内部除思考档位外的请求体哈希在四台机器上均相同。原始 `mini.yaml` 带有 `reasoning_effort: high`。固定 High 若进入别名调用会使三个别名都实际发送 High。正式研究入口在初始化时已经清除该字段，直接拒绝残留的 `reasoning` 或 `reasoning_effort`。模型角色、正文和工具定义未因该清理改变。冲突是主动构造的本机对照。实际每次出站记录另由正式账本逐条核对。见 [逐条复核记录](lite_precedence.csv)。

## 工具返回后，分类器看到了什么

[原生钩子复核](native_turns.py) 用每次请求当时的消息前缀调用原版 `async_pre_routing_hook`。保留实际模板和工具，只替代外部传输。在 Jev 客户端边界比较原生输入哈希，包括回合、次数和独立内容数。对比时正式实验的摘要通过同一版本的 `aclassify`，原始消息则通过预路由钩子。输入相同的请求共用新计算的开局分数。见 [逐题输入记录](native_inputs.csv) 的 complexity 行和 [复核流程](RUNBOOK.md)。
