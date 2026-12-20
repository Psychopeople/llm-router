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

## 与正式安装版本一致的原版测试

这次对齐 [LiteLLM v1.113.2](https://github.com/BerriAI/litellm/tree/ef776b97d4c4ceca1b03216800cffe9f94bb18a3/tests/unit)，核对四个运行文件与判别器接口，再执行未经改写的测试、共享 conftest 和会话固定夹具。版本固定到提交 `ef776b97d4c4ceca1b03216800cffe9f94bb18a3`。2026-12-20 在 4 号机测了两套依赖组合，每套各通过以下 **1,842 项**。两轮是同一套测试，不能加倍累计。

| 测试文件 | HTTPX 0.29.0，实验安装版 | HTTPX 0.28.1，上游锁定版 |
| --- | ---: | ---: |
| [复杂度路由、会话与日志](https://github.com/BerriAI/litellm/blob/ef776b97d4c4ceca1b03216800cffe9f94bb18a3/tests/unit/router_strategy/test_complexity_router.py) | 1,472 | 1,472 |
| [Jev 分类器](https://github.com/BerriAI/litellm/blob/ef776b97d4c4ceca1b03216800cffe9f94bb18a3/tests/unit/router_strategy/complexity_router/test_jev_classifier.py) | 161 | 161 |
| [上下文压缩](https://github.com/BerriAI/litellm/blob/ef776b97d4c4ceca1b03216800cffe9f94bb18a3/tests/unit/router_strategy/complexity_router/test_context_compaction.py) | 102 | 102 |
| [推理强度能力检查](https://github.com/BerriAI/litellm/blob/ef776b97d4c4ceca1b03216800cffe9f94bb18a3/tests/unit/router_utils/test_reasoning_effort_capability.py) | 107 | 107 |
| 失败、跳过 | 0、0 | 0、0 |

每轮有 785 条警告，其中 651 条为 DeprecationWarning、13 条为 PydanticDeprecatedSince20、121 条为 UserWarning。未逐条处理第三方警告。首轮检查曾因缺少 Langfuse、FastAPI、orjson、websockets 等测试依赖而失败。补齐锁文件内的依赖后通过。未因此给正式执行器安装代理服务，也没有在正式运行中开启 LiteLLM 上下文压缩。

[复核入口](lite_upstream.py) 在控制机校验源码、测试和 [uv.lock](https://github.com/BerriAI/litellm/blob/ef776b97d4c4ceca1b03216800cffe9f94bb18a3/uv.lock)。首次使用 `--fetch` 才会下载固定版本的上游依赖。执行端在单独的 Linux 网络命名空间中运行，只有环回网络，使用 Python 3.12、安装版 LiteLLM 和一次性依赖目录。临时覆盖 66 份测试及附加依赖，另一套再覆盖 HTTPX。它没有重建锁文件中的每一个包。未运行完整 LiteLLM 项目或访问真实模型。

~~~sh
# 从 research/pro-v2-luna 运行，需要空闲的 Linux x86-64 执行机
python -B -m survey.lite_upstream 4 --fetch --locked-http
python -B -m survey.lite_upstream 4
python -B -m survey.lite_upstream 4 --locked-http
python -B -m unittest survey.test_lite_upstream
~~~

`--probe` 只检查可选代理依赖能否导入，不计为测试通过。目录 `local/survey05n/` 的 `lite-upstream-4.log` 和 `lite-upstream-4-locked.log` 保存最近一次原始结果。脚本在数量不符、有跳过项或执行文件摘要变化时退出失败。

## 原生用户轮次与会话固定

[可选接入](lite_session_router.py) 直接构造 1.113.2 的 ComplexityRouter。传入实现了上游 `evaluate` 的 Jev 客户端，每个实验组持有独立的路由器，每题传独立且稳定的 ID。对每次正常请求使用 mini-SWE-agent 准备好的消息和工具参数。代码只给路由器的参数副本加会话 ID，拒绝已有的会话标记和显式档位。格式修复沿用上一档，不调用该函数。

```python
from survey.lite_session_router import build, route

router = build("user_turn", jev_client)  # 在同一个事件循环内复用
effort, cause = await route(router, prepared_messages, request_kwargs, session_id)
```

`request_kwargs` 不含 model 和 messages。仅把返回的 effort 交给原执行网关。三个可选模式直接由原版 `async_pre_routing_hook` 处理，程序没有另写会话缓存。固定在这里指暂存路由器选择的档位，与 Luna 的提示词缓存无关。一次会话可跨多个工具批次，新的用户要求会触发 `user_turn` 重新分类。`session_affinity` 对新要求也优先用原档位，仍受上游的过期、升级和上下文约束。

在 4 台执行机上用 `python -B -m survey.lite_sessions --probe` 回放实际的 50 题和 768 次请求，禁用外网。给每题固定一份分类回复，检查原版组件的调用次数。每个模式都先测试两个同文不同 ID 的任务、一次工具返回和一条新用户要求，故意让后续分类返回不同档位。另有 1 次格式修复由执行器处理。

| 模式 | 显式会话 ID | 分类次数 | 工具轮沿用次数 |
|---|---|---:|---:|
| every_request | 有 | 767 | 0 |
| user_turn | 无 | 767 | 0 |
| user_turn | 有 | 50 | 717 |
| session_affinity | 有 | 50 | 717 |

这是加速回放，使用原版默认的 3,600 秒过期时间。没有测跨进程、远端 Redis、长时空闲或重启后恢复。每题只有一条真实用户任务，使用用户轮次后，模型从工具返回里获得的新线索不会触发重新分类。原实验则用每步更新的摘要判别，不能把减少的 717 次本地分类当成少发了 717 个 Luna 请求。

正式复核须先完成 `survey.native_turns --score` 与 `survey.lite_trace`，再运行 `python -B -m survey.lite_sessions`。此时每个分类请求都必须匹配实际原生判别的文本、问题摘要和答案。逐条核对同一前缀四种路径的档位，并用独立 HTTP 回放的消息摘要确认轨迹。[逐请求记录](lite_sessions.csv) 中 every、anonymous、turn、affinity 与上表顺序相同，列值为原版钩子返回的原因或执行器的 format_retry。formal 为实测摘要档位，native 为四条原生路径一致的档位。[公开检查脚本](verify_export.py) 在本地可重新核对。
