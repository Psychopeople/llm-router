# 五个项目如何接入同一套求解器

[实验、费用与判分](EXPERIMENT.md) · [交互对照](experiments.html) · [原始设计](PLAN.md) · [版本指纹](versions.json) · [复核步骤](RUNBOOK.md)

## 先分清实测与回放

**整题实测**用同一批 50 道非 Hard 题、同一 mini-SWE-agent 2.4.6、P2、Luna、镜像和判分规则。每种方法各生成一次。新增 11 组，另取历史同题四档和两种路由作为对照。表里的所有候选都落到同一 GPT-6 Luna 的思考档位。清单分类另调 Luna None，单独计费。三档不足以代表强弱模型组合。不同档位、会话与重试的实测记录见 [steps.csv](steps.csv)。

**离线对照**固定历史记录，替换输入、参数或进程调用方式，观察同一时刻是否会换档。从第一次换档开始，后续工具输出就可能不同。这些对照只说明决策差异，不提供新的通过率。原版单元测试、合成输入、真实请求回放和官方判分分别计数。

## 哪些上游源码实际执行过

| 项目和版本 | 正式路径复用的代码 | 单模型实验的改动 | 离线对照 |
|---|---|---|---|
| [vLLM Semantic Router 85ec9a31](VLLM.md) | 原版 Balance DSL、加权投影、分段与 Go 通道优先级 | 按首条可见消息的哈希复用已算好的 Vela 信号。MoM 只走评分。任务分流另查工具循环和长输入，通道映射成档位 | [实际开局与触发条件](vllm_routes.csv) · [原始信号转换](vllm_check.py) |
| [Switchyard 91549522](stage_native/README.md) | 原版 libsy 的 DirectClassifier、StageRouter、信号识别、TargetPool 与 drive | Direct 用正式摘要及原问题。Stage 把 bash 的返回码转成上游能识别的状态行，按批次还原对话 | [题面与近期消息窗口](direct_contrast.csv) · [状态行](stage_observations.csv) · [增量处理](stage_session.csv) |
| [CodeWhale c6db6999](cw_native/README.md) | 原始 Rust 双问定义、答案校验、置信度和节费逻辑，以及清单提示和解析 | 虚拟 Fast/Strong × 三个思考建议投影成三档。两种默认层不同。每批工具后也发起分类 | [同一回答开关对照](same_state.csv) · [门槛](GATE.md) · [清单和调用频率](cw_native/CATALOG.md) |
| [LiteLLM 1.113.2](LITELLM.md) | ComplexityRouter.aclassify、get_model_for_tier 及基于原版 Router 校验的别名配置 | 正式分类使用当前摘要。四种标签映射到三档。静态别名接上次 Session Policy，别名本身不选档 | [原生预路由输入](native_inputs.csv) · [用户轮次与会话](lite_sessions.csv) · [两条出站协议](lite_transport.csv) · [显式覆盖](lite_precedence.csv) |
| [gh-aw 48701bc5 与 gh-aw-firewall 3381f70d](gh_native.md) | InferLabels、Table.Route、原始 cost-balanced 表，原 JS 的 buildSummary、selectAdaptive、applyRun | 查表组补 Vela 难度，继承可映射 OpenAI 候选的档位。自适应组设三个逻辑名，按实际到达顺序逐题反馈。正式组分开运行 | [原生标签](awf_labels.csv) · [仅 Luna 的候选池](offers.csv) · [排序与自适应串联](gh_controller.md) |

共同判别器 [Open-Jev](SYSTEMONE.md) 的本地权重、温度和量化版本在 [versions.json](versions.json)。正式使用本机服务，协议复核改用原版服务与归档分数。原始输入对照另在 CPU 上用原模型重新判别。随后把原始输入和各自的新分数一起接回 [原版 HTTP 服务](native_http.csv)。两种检查不重复计入正式费用。

## 使用入口

- [routing.Survey.decide](routing.py) 接受本次请求之前可见的消息、前次用量和请求 ID。[plan.ARMS](plan.py) 为完整实验组清单。每次新任务创建独立实例，结束调用 `close()`。使用真实模式前按 [运行手册](RUNBOOK.md) 准备部署，直接调用某些组会产生模型费用。
- [native_adapters](native_adapters.py) 接 vLLM、Switchyard、LiteLLM。[cw_native](cw_native/__init__.py) 调用 Rust，[gh_native](gh_native.py) 连接 Go 和 JS。保留的 [cw.py](cw.py) 和 [gh_routes.py](gh_routes.py) 只作历史或独立检查用途。正式入口没有在二进制缺失时切回这些实现。
- [常驻进程](STREAMS.md)、[Switchyard 增量会话](stage_native/README.md)、[Open-Jev 官方协议客户端](jev_systemone.py)、[LiteLLM 会话策略](lite_session_router.py) 均为显式选择的离线验证路径。没有把这些改动混回原批次。
- [verify_export.py](verify_export.py) 可从发布表离线复算。核验上游原始消息、分数、模型调用、判分和账本的命令另见 [RUNBOOK](RUNBOOK.md)。原始轨迹保留在五台工作机，仓库仅发布分析所需的摘要和数值。

## 上游测试覆盖

实验 005 的 287 项本地自动化测试全部通过。覆盖固定输入与费用核验、工具和格式重试、各项目接口、长输入拒绝、请求去重、恢复和反馈时序。复现命令在 [运行手册](RUNBOOK.md)。以下上游测试另计。

| 范围 | 通过项 | 边界 |
|---|---:|---|
| [vLLM Go](go_upstream.md) | 32 个顶层测试、40 个子测试 | 含 Balance 的 33 个场景。离线构建只编译相关源码，未使用的依赖以空类型或遇调用即失败的占位隔离 |
| [vLLM 阶梯与会话](vllm_session_tests.md) | 70 个顶层测试、112 个子测试 | 历史两组和别名组所用的模式、效用与工具逻辑。另对照[原始参数与单模型设置](session_native/README.md) |
| [Switchyard Rust](stage_native/README.md) | 503 | libsy 全部库单测，其中 200 项在本轮相关模块 |
| [CodeWhale Rust](cw_native/upstream_tests.md) | 23 | 9 项不需要清单，14 项用固定清单，按原函数提取后运行 |
| [LiteLLM Python](LITELLM.md) | 1,842 | 复杂度、Jev、上下文和推理强度四组。部署版和锁定版 HTTPX 均通过，同一用例计一次，每轮有 785 条第三方警告 |
| [gh-aw-firewall Go](go_upstream.md) | 35 个顶层测试、490 个子测试 | 标签、表格及查表，使用隔离依赖 |
| [gh-aw 与防火墙 JS](gh_upstream.md) | Jest 1,001，Vitest 295 | 路由、API 控制器与历史反馈。进程在无外网环境中运行 |

这里没有测试所有上游项目的完整部署、多模型供应商、不同模型间共享缓存或多轮用户反馈。上游测试通过只能证明这些版本对应的代码路径在给定夹具中表现符合预期。
