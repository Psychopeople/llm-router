# 单模型三档的统一计量与任务进展

这两个步骤只负责记录和核验。原有选档规则、冷却参数、上下文处理逻辑和正常提交条件保留。进展记录不会触发升档、降档或提前结束。默认服务配置没有开启进展接收。

## 可以直接运行的离线检查

在项目根目录使用项目的 Python 虚拟环境。下面的预览不会创建运行目录，不启动 Docker，也不请求模型。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m pytest -q
& $py -m scripts.run_calibration --mode effort --run-id preview --stage all --dry-run
& $py -m scripts.run_calibration --mode effort --run-id preview --stage all --dry-run --repeats 2 --strategies low medium high auto-router auto-progress
```

默认题目沿用校准清单中的两道开发题，方便检查入口。第一条预览列出 8 条轨迹，第二条列出 20 条。后一条显式选择了 [Step 03 的进展策略](step03.md)。只想观察新建议时，给原四组加 `--progress-shadow` 即可。去掉 `--dry-run` 后，生成阶段会按选中的组别请求模型。

Linux 主机上若已安装项目虚拟环境和独立的 SWE 环境，可以检查真实的客户端序列化、回环 HTTP 网关和分项计费。下列脚本使用临时目录、模拟命令和内存中的上游响应，不加载题库或启动容器。

```bash
.venv/bin/python tests/check_effort_pipeline.py --swe-venv ~/swe-venv
```

预期每个会话都有一次格式错误、一次纠正和一次提交。Step 03 的集成检查包含五组，共有 35 条请求记录、5 次被拒绝的动作、30 次已关联的进展更新。费用由模拟计数生成，不能据此推断实际模型费用或性能。

## Step 01　统一入口和账本

| 入口 | 行为 |
|---|---|
| 省略 `--mode` 或选择 `protocol` | 保留原始固定中档的文本与原生工具校准。报告继续要求中档、显式选档且没有切档。 |
| `--mode effort` | 使用原生 Bash。默认包含 `low`、`medium`、`high` 和旧 `auto-router`。四组统一关闭遮蔽、交接和额外 Judge。 |
| `--strategies`、`--repeats` | 按策略和重复轮次分目录。每个题目独立使用会话和容器。根据运行编号打乱起始顺序并在不同题目间轮换。 |
| `--cases` | YAML 字典，键是题号，值是离线可见测试的相对文件路径。默认使用 [校准配置](../config/calibration.yaml) 中的清单。 |
| `--public-targets` | 可选 YAML 字典，键是题号，值是执行前已知的公开 pytest 用例 ID 列表。未提供的目标状态保留为 `unknown`。 |

公开目标文件的格式如下。这里只展示虚构题号，实际题号须出现在所选题目清单中。

```yaml
example__repo-1:
  - tests/test_parser.py::test_empty_string
```

独立终评、额外探测和事后复测的用例及结果不得用作公开目标。运行中的进展记录只读取执行器自身产生的动作和测试事件。设定公开目标不会额外运行测试，也不会修改提示词。

### 怎么查看一条请求

1. `manifest.json` 固定公共设置、组别和顺序。网关保留选档时使用的原始价格，`usage_prices` 只用于统一核算用量。更换实际部署配置后，原先准备的运行编号不能继续生成。
2. `attempts.jsonl` 中的 `step` 是逻辑动作号，`attempt` 是该动作的第几次请求，`calibration_id` 唯一标识一次尝试。格式错误占用请求和费用预算，下一次重试保留逻辑动作号。
3. `routing.jsonl` 记录推荐档、选择原因、被阻止切换的原因、实际使用的档位和目标思考强度。前缀重放时，查看 `target_effort`，顶层配置可能仍是较早的基准档。
4. `actions.jsonl` 只记录实际执行。通过同一个 ID 关联命令摘要、退出码、提交补丁摘要、工作区版本以及 `agent_tests.json` 中左闭右开的 `test_slice`。
5. `ledger.csv` 合并网关、执行器、进展和轨迹。每条记录分别计普通输入、缓存读、两类缓存写和输出。缓存写别名只计一次，推理已经包含在输出内。用量不完整时总费用为未知。缺少对应条目、重复执行、跨组串号或金额冲突会中止核对。

计时单位在字段名中标出。`session_wait_ms`、`progress_ms`、`decision_ms`、`context_ms`、`request_build_ms` 依次记录会话等待、进展核验、策略、上下文处理与请求构造。`pre_send_ms` 覆盖从入口到发送前的整个区间，不能与上述各项相加。`action_ms` 和 `capture_ms` 分别记录执行器的动作与事后采集开销，首次采集耗时单独保存在 `initial_workspace.json`。

### 离线核对和阶段边界

`--stage ledger` 从已有完整生成记录写出 `ledger.csv` 与 `ledger_summary.json`，不需要官方判分。它需要生成阶段的预测、轨迹和预检环境记录。`--stage report` 还会检查官方判分及补丁身份，生成 `summary.json` 和 `report.md`。两者都可能更新运行目录中的报表，复查历史归档时可先复制到临时目录。

`--stage prepare` 需要真实数据和镜像。`--stage generate` 和 `--stage all` 在没有 `--dry-run` 时会调用真实模型。分阶段执行时，准备和生成须提供同一配置、题目、目标、策略和重复次数。费用限制在下一次请求前检查，末次请求可能超出估价阈值。

## Step 02　按证据更新进展

每次尝试产生一条 `progress.jsonl` 记录，和请求账本使用相同的标识。观察结果的变化只能说明出现了新信息，不能直接证明任务已经完成。

| 发生的事情 | 记录方式 |
|---|---|
| 格式不合法、模型请求异常 | 记录为 `format_error` 或 `request_error`，没有执行动作。 |
| 缺少命令、pytest 无法启动 | 记录环境问题或未验证。测试没运行时不能算通过或失败。 |
| 首次在原始代码复现公开目标 | 记录 `first_reproduction`。未指定目标时只记实际失败。 |
| 相同用例在修改后再次出现相同失败位置和信息 | 记录 `repeated_failure`。缺少错误指纹时不推断同一断言。 |
| 原始版本通过的用例在修改后失败 | 只有执行环境、用例集合和测试文件可比时才记录 `new_regression`。 |
| 只运行部分测试 | `tests` 概括已观测用例，`targets` 另报指定目标覆盖情况。两者都不能代替最终判分。 |
| 测试后又修改代码 | 作废当前验证。测试开始、结束和动作后的版本必须一致。 |
| 探针不可用、测试结果冲突、混合环境 | 保留动作记录，无法确认的验证结论为未知。 |

代码指纹包含 Git 基准、已修改文件的内容和模式、删除和未忽略的新文件。未跟踪的 `patch.txt`、Python 字节码和 pytest 缓存不计入。单次采集最多处理 2,048 个路径、16 MiB 文件内容，超过限制返回未知。快照记录边界时刻，无法检测两次采样之间修改后又完全还原的瞬时变化。

网关只在显式启用 `collect_progress` 时接收最多 2 KiB 的 `X-Router-Progress`。该字段承载上一次执行的摘要，绑定会话、来源请求、本次请求、逻辑步骤、重试号、环境和版本。原始命令、文件路径、测试名和判分都不在字段中。摘要缺失、过期、乱序或无效时仍按原有规则路由。校验用于关联受控执行器的记录，不验证任意外部客户端的真实执行情况。

### 只读回放

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m scripts.replay_progress experiments/calibration-2x2-20261212T0513Z --group native
```

将示例路径替换成已有运行目录。增加 `--details` 可查看逐请求 JSON。回放不读取额外的可见测试、官方判分或离线基线，不会写入原目录。旧校准日志缺少版本和测试绑定，仍可检查格式、环境问题与动作序列，验证状态保留未知。新三档记录会逐条重建状态，并在生成账本时校验上一次进展与下一次网关请求的关联。

## 主要代码

- [配置和运行清单](../scripts/effort_plan.py)、[入口](../scripts/run_calibration.py)、[对账与报告](../scripts/calibration_report.py)
- [执行器](../scripts/calibration_agent.py)、[Git 工作区采集](../scripts/workspace_evidence.py)、[pytest 探针](../scripts/calibration_probe.py)
- [进展归因](../scripts/progress_tracker.py)、[逐次记录](../scripts/progress_recorder.py)、[网关摘要](../app/progress.py)、[离线回放](../scripts/replay_progress.py)
- [跨环境离线检查](../tests/check_effort_pipeline.py)
