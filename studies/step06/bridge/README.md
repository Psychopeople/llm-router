# Step06 官方执行框架与外部路由

研究模块从 [api.py](api.py) 导入 `RouterState`、`RouterDecision` 或 `ExternalRouter`。训练、特征截取、档位映射与阶段判断都留在研究模块。部署和运行见 [RUNBOOK](RUNBOOK.md)，复核结果见 [离线验收](ACCEPTANCE.md)。直接在仓库根目录运行 `python -m studies.step06.bridge.replay` 可以离线看到三档决策。

## 最小接入

在 worker 的 Python 环境安装自己的模块，例如 `my_study.router`。无需继承框架类。构造器每组每个 worker 初始化一次，实例在同组题目之间保留，框架每题新建 `Selection` 与 `Session`。

```python
from studies.step06.bridge import RouterState, RouterDecision

class MyRouter:
    def decide(self, state: RouterState) -> RouterDecision:
        return RouterDecision("medium", {"medium": 1.0}, {"reason": "example"})
```

```json
{
  "group": "my_study",
  "mode": "external_step",
  "router": {"factory": "my_study.router:MyRouter", "kwargs": {}},
  "feedback": "frozen"
}
```

`decide` 也可返回同结构的 JSON 字典。`effort` 只接受 `low`、`medium`、`high`。原始多分类标签由适配器映射，`probabilities` 可保留原始分类的字符串键及归一化概率，`metadata` 可保存原始分数、映射、模型版本和 `reason`。两个可选字段默认空字典。只允许可序列化的有限值。无效输出、异常、超时均停止本次运行并留下记录，避免静默替换实验策略。

| `mode` | 每次请求前的操作 |
| --- | --- |
| `fixed_low` / `fixed_medium` / `fixed_high` | 直接指定档位，不加载路由模型。见 [fixed.json](fixed.json) |
| `auto_progress` | 不指定档位，由冻结网关运行原有 v2 auto-progress |
| `external_task` | 首次调用 `decide`，本题后续请求复用推荐 |
| `external_step` | 每个模型请求调用一次 `decide`，包括格式重试。见 [dynamic.json](dynamic.json) 与 [Cycle](mock.py) |
| `external_stage` | 每个请求调用外部 `stage(state) -> str`。首次及阶段名变化时才调用 `decide` |

每个请求都有一条选择记录，`reused` 标注复用。阶段必须为非空字符串。框架不猜测阶段。各策略都调用 [worker.episode](worker.py) 和 [run.grade_episode](run.py)，采用一样的模板、环境检查、记账和评分过程。

## 送入路由器的全部字段

`RouterState` 是请求发送前的独立快照。列表和字典也会复制。只从可见题面、此前已经交付的回复、真实工具结果、工作区快照和已结算用量构造。首轮没有工具历史、进度或用量。路由方应自行裁剪上下文，摘要和特征只进入自己的服务或日志。

| 字段 | 类型与含义 |
| --- | --- |
| `experiment_id` / `group` | 字符串，部署目录名和组名。学习状态至少按这两项分区 |
| `session_id` / `instance_id` | 字符串，每组每题的独立会话键和 SWE-bench 题号 |
| `step` / `attempt` | 从 1 开始的整数。有效动作推进 step，格式错误保持 step 并增加 attempt。一批工具属于一个 step |
| `request_id` | 本次请求的唯一标识，对应网关和原生记录的 `calibration_id` |
| `problem_statement` | 原始可见题面文本 |
| `messages` | 完整的 mini 官方消息列表，含 system、任务、历史 assistant、每条 tool 和官方格式纠错，保留原有 `extra` |
| `recent_tool_calls` | 上一轮实际有工具执行时的官方调用数组，含 `id`、`function.name`、`function.arguments` |
| `recent_tool_results` | 按真实执行顺序排列。含 `index`、`tool_call_id`、`command`、原始 `output`、`returncode`、异常、耗时和识别事实。提前提交后未执行的调用没有伪造的返回。格式纠错后这两个数组为空，之前的记录仍在 messages |
| `modified_files` | 最近工作区快照的相对路径数组。首轮为空，快照不可用时可为 null |
| `error_history` | 历史错误列表。工具错误带 step、index、类别、工具、退出码和之前发现相同缺失的轮数，格式错误带 attempt 和请求号 |
| `test_results` | 各测试命令的 runner、status、退出码、可识别的通过和失败数、版本、证据类型、是否与当前版本一致。它们仅描述 Agent 跑过的可见测试 |
| `progress` | 上一轮结构化进度，首轮 null。含 phase、kind、version、previous_version、changed、paths、tests、checks、remaining 等。格式重试保留工作区版本 |
| `previous_effort` | 最近一次 completed 已提交的档位，初始 null |
| `previous_usage` | 最近计费响应的输入、输出、推理、缓存读取、写入、12 小时写入及未缓存 Token，字段同下方用量。初始 null |
| `effort_history` | 历次收到的完成或 incomplete 响应的 request_id、step、attempt、effort、status、committed |
| `cache_statistics` | `read_tokens` / `write_tokens` 为累计已知值，`last_read` / `last_write` 为上次计量，缺失时为 null |
| `remaining_budget` | 剩余主模型估算费用额度，单位 USD |
| `remaining_steps` | 剩余模型请求数，包含当前即将发出的这次 |
| `remaining_seconds` | 从本题开始计时的剩余秒数，浮点数 |

`usage` 包括 `prompt_tokens`、`completion_tokens`、`reasoning_tokens`、`cached_tokens`、`cache_write_tokens`、`cache_write_12h_tokens`、`uncached_tokens`。总 Token 只加输入与输出。推理与缓存字段是细分项。按冻结价表和网关实际回执核对费用，推理服务自身的计算费用需由研究模块另计。

## 切换与缓存

1. `Selection.select` 记录原始推荐 `decision` 和推理延时 `router_ms`，包含适配器调用及必要的状态复制。`total_ms` 另含可选约束耗时。网关自身耗时在 `receipt.decision_ms`，使用 auto-progress 时看这个值。
2. 可在外部模式单独配置 `"constraint":{"factory":"my_study.gate:Gate"}`。`Gate.apply(state, decision)` 每次返回一个新的 RouterDecision，包含约束后的档位和原因。该接口适合实现冷却、切换惩罚等单独变量。[KeepPrevious](mock.py) 仅用于测试。想做纯外部对照就省略整个 constraint。
3. 固定和外部模式通过 `X-Force-Profile` 把选定档位传给网关，绕过原生自动分类及切档治理，包括原生切换惩罚、滞回和冷却。需要研究这些机制时，显式接入约束，或单独使用 `auto_progress` 对照。框架移除旧驱动默认附加的消融头。每组可显式配置 `ablations` 数组，支持 `no_handoff`、`no_masking`、`no_slow_path`、`no_cache_penalty`。冻结 P2 配置已关闭遮蔽与交接，强制档位下关闭原生切换惩罚也不会产生额外对照。
4. 默认 `configuration_update=true`。同会话沿用 `prompt_cache_key=session_id`，在稳定基准档位上重放已提交的切换历史。设为 false 可对照直接改变顶层 effort。此开关是网关配置，同一次部署各组必须一致，开关对比要用不同部署名。
5. `recommended_effort` 是原始推荐，`constraint` 和 `forced` 是约束与强制值，`gateway_effort` 是网关决定，`upstream_effort` 根据实际发出的请求体顶层 reasoning 和最后一条 configuration_update 解析。可验证发给上游的有效参数，无法独立观测供应商内部实际计算量。额外记录 `gateway_reason`、`receipt.updates`、`cache_before/after`、`switch_requested` 和已提交的 `switched`。
6. incomplete 记录用量并允许下一轮绑定正确进度，保留上次已提交的档位及切换历史。失败不会推进已提交状态。回执缺失、会话错位、强制档位不符或账单不一致均停止并留证，禁止自动重发模型请求。

## 远程接入与反馈

将 `router` 替换为 `{"url":"http://127.0.0.1:9100","timeout":10}`。也可为 `constraint` 配置另一服务。使用受信环境，推荐 SSH 隧道或 HTTPS，默认超时 10 秒，最大 120 秒，不跟随重定向。请求为 JSON POST，响应为 JSON，回调可返回空的 2xx。服务端按 `Idempotency-Key` 幂等处理。

| Python 方法 | HTTP 路径 | 请求和返回 |
| --- | --- | --- |
| `decide(state)` | `/decide` | 顶层为 RouterState 的所有字段，返回 RouterDecision |
| `stage(state)` | `/stage` | 同样的状态，返回 `{"stage":"repair"}`，仅阶段模式需要 |
| `apply(state, decision)` | `/apply` | 请求带 state、decision，返回 RouterDecision。仅显式启用的约束服务需要 |
| `on_request_complete(state, decision, response, usage, cost)` | `/on_request_complete` | 返回的 response 含 `model_response` 与 `gateway`。在本次计量核对后、执行工具前调用，含收到且已计费的格式错误和 incomplete。工具结果在下一次状态和整题轨迹中可见 |
| `on_episode_complete(instance_id, trajectory, resolved, total_cost, total_tokens)` | `/on_episode_complete` | 仅通过正式报告核验后调用。trajectory 含 experiment_id、group、session_id、official、requests、actions、progress。判分脚本、隐藏用例、标准补丁不进入回调 |

`feedback` 默认 `frozen`，不触发学习回调。`request`、`episode`、`both` 选择所需粒度。Python 回调按上述参数名传入关键字，缺省方法跳过。HTTP 回调 body 以参数名为键，另含 `event_id`，与幂等头相同。Python 模块自己负责在冻结模式保持权重不变。每个 worker 每组顺序运行，跨机器统一学习需要独立的共享服务和明确更新顺序。不要在不同组共享可变的全局模型、状态目录或学习队列。

发送前以独占创建的方式写入 `feedback/<event_id>`，确认后写 `.done`。同目录已确认事件不重复发送。网络中断可能发生在服务完成更新但调用方尚未写确认的时刻。此时保留未确认文件并停止，按事件号对账，服务端应将去重键与更新事务一起持久化。框架提供至多一次主动投递，无法仅靠网络调用保证跨机恰好一次更新。

## 可见测试的边界

[observe.py](observe.py) 只读工具原始输出，支持 pytest、unittest、Django runtests 和 SymPy bin/test。不注入 pytest 插件、不改工具环境、不安装缺失工具。把工具缺失、依赖缺失、空搜索、权限、超时、命令错误、收集失败与测试断言失败分开，保留同轮多个调用。仅在单一明确命令、结果可读、工作区版本已知且未变化时更新进度中的通过或失败。混合命令、日志不全和作用域不明时保留原始证据，不推断通过、不推断新增回归，也不据此强制结束任务。


### 如何读取逐调用证据

`recent_tool_results[i].evidence`、`test_results` 和 `error_history` 可用 `request_id`、`tool_call_id` 和 `index` 关联。同批保留 `requested` 与 `executed`，遇到中途提交只记录实际执行的命令。每次实际调用的前后版本由 `version_before`、`version_after` 表示，整批边界由 `batch_version_before`、`batch_version_after` 表示。两个调用之间额外读取一次工作区快照，不向官方消息添加任何内容。缺失中间快照时保持未知，不用批次版本推断中间状态。

| 字段 | 解释 |
| --- | --- |
| `source` | `tool_output` 为工具事实，`runner_summary` 为测试摘要，`runner_output` 为其他测试输出，`submission` 为提交 |
| `confidence` | `observed` 表示观察到的工具事实，`candidate` 表示候选，`verified` 表示满足单工具、直接命令、版本未变和退出码一致的条件 |
| `limitations` | 未采信的原因，包括多工具、复合命令、版本变化或未知、退出码冲突、中断及结论不明确 |
| `verified` / `current` | test_results 中前者标识当时可验证的结论，后者要求仍是本版本同一命令最新的有效结论。重跑收集失败时旧通过记录保留，但 current 为 false |
| `suspected_test_failure` | 错误历史中的候选失败，包括管道或复合命令输出的失败摘要。只有满足验证条件才写 `test_failure` |

同版本同命令连续得到相同结果时，忽略测试计时变化并标记停滞。重复失败对应 `repeated_failure`，`steps_without_progress` 从第二次起递增。若只有部分命令仍保有已验证的通过结论，汇总为 `partial`。已有可信失败时仍报告失败。


## 反馈冲突排查

请求和整题回调都用事件号及规范化 JSON 的 SHA-256 摘要核对内容。发送前的 `feedback/<event_id>` 和成功后的 `.done` 均保存事件号与摘要。旧版记录可由 kind 和 identity 重建事件号，再用旧版发送前记录的 payload_digest 比对。已确认且同内容的重复事件直接跳过。

同一事件号收到不同内容时，框架停止并报 `Feedback conflict`，将原摘要、新摘要、事件类型和确认标记是否存在追加至 `feedback/conflicts.jsonl`，不写入反馈正文，不覆盖原记录。缺少确认、残缺的标记或孤立的确认文件都会阻止重发。核对服务端幂等键、原始用量及正式判分后再人工处理。
