# gh-aw 原生决策器

[原映射说明](gh_routes.md)中的 Python 代码保留用于离线交叉验证。真实决策入口是 [gh_native.py](gh_native.py)。它不导入 Python 版算法，缺文件、校验失败、子进程异常和回执冲突均会阻止该次决策。运行时不访问外部服务，不传入隐藏测试、标准补丁或其他组成绩。

## 哪些地方直接执行上游代码

| 环节 | 实际执行的原始代码 | 实验适配 |
|---|---|---|
| 标签 | [AWF InferLabels](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/heuristics.go) | 提取模板中公开的 PR 正文。原规则把难度留空，改用既有 Vela 难度信号四舍五入到 0～4 |
| 查表 | [ParseTable](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/table.go)、[Table.Route](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/route.go) 和未经裁剪的 [cost-balanced.json](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/routing/cost-balanced.json) | 上游先对 OpenAI 的 Low、Medium、High 候选排名，继承首选档位，将执行模型统一为 GPT-6 Luna |
| 历史摘要 | [gh-aw buildSummary](https://github.com/github/gh-aw/blob/48701bc5869d8454b76eed3728aada772bb06d5f/actions/setup/js/prepare_routing_history.cjs) | 单个修复工作流，Medium 冷启动，每轮仅一个活跃任务。总计 20 次挑战预算 |
| 自适应选择 | [AWF selectAdaptive](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy/adaptive-select.js) | 用三个逻辑别名绕开上游对同一模型不同档位的合并。保留官方每个候选的 20 次限制 |
| 反馈写回 | [gh-aw receiptBound 和 applyRun](https://github.com/github/gh-aw/blob/48701bc5869d8454b76eed3728aada772bb06d5f/actions/setup/js/routing_history.cjs) | 只接纳前序已完成题的官方成败和模型账单，逐条校验档位并重建序列。未判分不反馈。已判分但账单不全时按已知小计反馈，第 33 题如此，之后保留该历史 |

Go 文件按原始字节提取，共六个。仅以 [gh_table_main.go](gh_table_main.go) 代替原命令行入口，保留官方表校验、标签、过滤和排序。JS 部分直接用 Node 加载完整的官方模块，无片段重写、npm 依赖或 GitHub Actions 运行时。[gh_driver.cjs](gh_driver.cjs) 负责序列、计价单位和回执衔接。每轮调用会在内存重放此前结果以重建状态，不会重新执行题目或重复持久化反馈。只使用顺序，每轮在逻辑时钟前进一分钟，整轮都在 60 天窗口内。

查表与自适应分组独立。原版 [工作流控制器](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy/routing-controller-pipeline.js#L116-L135) 使用当题候选排名。本轮自适应组向原选择器提供固定的 Medium、Low、High 顺序。结果只覆盖这一候选集的反馈选择，未检验两组串联的效果。

同一模型三档单价相同，未测档位的主要差异来自用量。采用上一轮的 0.005 美元失败价值，对应 AWF balanced 的 500 记分单位。在选档器的临时报价接口中，以一个完整工作流为一个虚拟输出单位，通过 [独立画像 100 题](../../routefm-150/original/episodes.csv) 的费用比计算尚未试用的档位相对价格。该单位只在选择器调用期间用于换算，未进入官方历史记录、Token 账本或模型请求。已试过的档位使用本组账单，费用平滑、衰减、比较和接替均由上游实现计算。

## 构建和部署

在 `research/pro-v2-luna` 目录运行。使用 Python 3.10+、Node 18+ 和 Go 1.27。当前 Windows 主机构建版本为 Python 3.12、Node 24.22.3 和 Go 1.27.5。

```powershell
python -B -m survey.gh_build --fetch
python -B -m unittest survey.test_gh_native -v
```

已缓存两份上游源码存档时，省略 `--fetch` 即可离线构建。可用 `--go` 指定 Go 编译器路径。工具从 `local/survey05/gh-aw.tar.gz` 和 `local/survey05/gh-native/awf.tar.gz` 读取白名单文件，逐个校验 SHA-256。Go 编译关闭模块下载和 CGO，启用 JSON v2，构建 Windows 和 Linux amd64 程序。构建产物、上游文件和两份 MIT 许可位于 `local/survey05/gh-native`，不提交二进制或外部归档。

用 `survey.gh_native.deployment()` 获取 Linux 部署清单。将返回的 20 个路径按原文件名放在同一目录，设置 `gh-table` 可执行。Node 可从同目录的 `node`、系统 PATH 或 `GH_NODE` 指定的绝对路径加载。若上游文件与构建清单在独立目录，可用 `GH_NATIVE_DIR` 指向该目录。原版选择器和历史聚合文件缺失时不允许启用 Python 替代。

```python
from survey import gh_native
choice = gh_native.table("Fix this package", {"difficulty": "1.1"})
first = gh_native.adaptive([])
second = gh_native.adaptive([{"effort": first["effort"], "solved": 1, "usd": 0.004}])
```

## 离线核验

2026 年 12 月 19 日本地 8 项检查全部通过。

- Go 读取 240 项原生路由表。上次 63 个不同公开首轮输入和 96 个合成输入的标签、排名、来源候选、档位与 Python 映射一致。
- 32 串各 50 个合成历史前缀直接经过 Node 原生三阶段处理，1,600 次选档、动作角色、在任档位、拟任档位和探索次数均与独立实现一致。成本和概率的最大绝对误差低于 1.1 × 10⁻¹⁷。
- 其中 8 次理由文本不同。在同一个候选已经用完 20 次挑战时，原版先剔除该候选，返回 `no_challenger`。最初的 Python 对照只检查总预算，返回 `explore_denied`。实际执行保留上游理由。先前的简版选择器对照使用相同的外部汇总并把候选测试计数设为零，未测到此差异。
- 另核对了失败接任、回执绑定、异常历史、文件缺失与摘要篡改。Linux amd64 编译产物通过 ELF 头和 Go 构建参数检查，SHA-256 为 `857fee2d901882d3b194b4bc3bb6357d0210145860dc588f29ffdf5f5e8e714c`。本地实际运行的是 Windows 对应程序。跨平台上线仍须在目标节点检验运行时。

## 顺序敏感性

[order_replay.py](order_replay.py) 使用实验 002 里 Low、Medium、High 的 150 个历史结果，按题号查表。每条序列从空状态独立开始。每一步将此前已经被选中的档位、官方结果和已知费用交给原版 JavaScript，通过相同的 [gh_driver.cjs](gh_driver.cjs) 计算决策后，才读取当前题对应档位的旧结果。当前题的身份、其他档位的成败、未来动作和正式在线组的反馈不会传给选择器。四台执行机与线上工作流不参与。

从 `research/pro-v2-luna` 运行 `python -B -m survey.order_replay`。按题单顺序、逆序各运行一次，再用种子 20261220 抽取 1,000 个完整排列。统计部分只使用这 1,000 个排列。每条序列都保持原先的 Medium 初始值、20 次探索限额和未观测档位先验。运行 `python -B -m survey.order_replay --verify` 核验题单、驱动文件、历史输入摘要、费用及得分。结果表中的 `L/M/H` 是实际选择，`s/t` 对应 serve 和 test。序号从 0 开始。

这是利用固定档单次样本做的顺序敏感性分析。一个任务在同一档位的先前观察被重复使用，无新模型调用或判分。部分早期档位可能有无用量回执的异常，沿用原实验的已知费用。统计区间是排序后的实测分位数，不能用来推断换一批题的通过率或模拟独立重复 1,000 轮的方差。

### 原生失败代价

运行 `python -B -m survey.gh_levels`。沿用相同的 1,000 个排列、独立的空初始历史、相同候选和成本先验。原版 `adaptive-select.js` 的 economy、balanced、robust 分别为 100、500、2,500 个成本单位。按本次适配的 100,000 单位折算一美元，一次失败相当于 $0.001、$0.005、$0.025。这个值只参与策略的内部评分，没有从模型 API 额外扣费。

[gh_levels.py](gh_levels.py) 在独立临时目录传递原生 level 选项，同时把美元换算固定到正式 balanced 的比例。上游 JS 选择器和历史模块均按摘要验证。先用 16 条序列各 10 个前缀验证 balanced 的完整输出和线上驱动一致，再独立复核另两种级别。正式实验保持原始 balanced 设置。运行 `python -B -m survey.gh_levels --verify` 可检查历史数据、逐行成本和配对顺序。

### 自适应选档的计时边界

正式部署中，控制端先调用 gh_native.adaptive，再把选择保存在租约中。执行器启动后读取租约。steps.csv 的 latency_us 只覆盖执行机取证和读取，latency_scope 标记为 worker_only_excludes_selector，不能用它报告上游 JS 的耗时。因此 summary.csv 的历史自适应组不填在线 P50 与 P95。

完成 50 次选档后，可在实验目录执行 `python -B -m survey.gh_clock`。这会在原 0 号控制机逐一构造每次选择之前的历史，每个历史单独调用相同的 Python 入口三次。每次都校验上游文件并启动 Node 22.16.0，核对原始 JS 选择和决定依据。逐题三次耗时以纳秒写入 workflow.csv，汇总对每题中位数再取全体分位数。该离线测量不包括 HTTP、锁竞争、落盘和等待另一道题判分的时间，系统负载也会影响时长。使用 --sample 可以只复查最早三个前缀，不写正式测量文件。

### 反馈费用敏感性

第 43 次选择对应第 33 题。HTTP 504 发生后，工作流记录失败及前四步已知费用。 [gh_impact.py](gh_impact.py) 复用原驱动，复制每次选择前实际收到的反馈，只改变第 43 条的费用。除原值外，增量依次使用此前 403 条 Low 请求中位数、同一批最大值，以及 $0.005、$0.01、$0.025、$0.10 和 $3.00。后五个值为压力测试，不是价格预测或实际支出的上下界。

每次先检查原始选择与账本逐字段相同。若某条序列的档位首次改变，立即停止该序列，不让原来的判分充当另一档的结果。由于尚无新轨迹，这个检查只能说明选档对假设增量的反应。序列与题号在正文从 1 开始，CSV 的 sequence 从 1 开始，index 为从 0 开始的题单下标。原始凭据和正式反馈均不写回。

### 冻结工作流的运行时

正式服务使用 Node 22.16.0 和 V8 12.4.254.21-node.26。原生历史聚合器用 `Math.pow(0.98, age)` 计算衰减。复核前 44 条选择时，本机 Node 24.22.3 有 19 条的证据字段末位不同，最大绝对差约 1.78 × 10⁻¹⁵，选档、理由和原始选择回执不变。换用 Node 22.16.0 后，44 条完整记录逐字段一致。检验并未放宽数值容差。

[运行时检查](gh_runtime.py) 只作用于离线回放。Windows x64 将[官方 Node 22.16.0 发行版](https://nodejs.org/dist/v22.16.0/)中的 `win-x64/node.exe` 放到 `local/survey05n/runtime/node-v22.16.0-win-x64/node.exe`，也可以设置 `GH_NODE` 为其绝对路径。文件哈希可用[上游摘要](https://nodejs.org/dist/v22.16.0/SHASUMS256.txt)核对。Linux x64 使用与控制端一致的可执行文件。仅本机默认路径和 GH_NODE 是查找入口，系统 Node 无需替换。

| 平台 | node 可执行文件 SHA-256 |
| --- | --- |
| Windows x64 | `c5ff4c736112dd483c750fd4149d30c8a116db1a49b8b3ec88be4b65e6c86c19` |
| Linux x64 | `8142d37c6f2f372ef040419e7a111a6baf17df89f8078d02447d6c639ae20c1d` |

固定运行时先校验文件摘要，再检查版本、V8 和代表性的衰减数值。原部署文件保持冻结。完整判分前的快照复核也会对每条已选档的历史执行原版 JS。

同一台本机分别用 Node 24.22.3 和 22.16.0 执行 economy、balanced、robust。每档各 1,002 条完整历史，共 3,006 条。两版导出的顺序、选档、探索或常规身份、通过数和费用文件逐字节一致。三份原始离线 JSON 的摘要如下。它们只保存选择及汇总记录，不包含上文出现末位差异的中间权重。

| 设置 | JSON 文件 SHA-256 |
| --- | --- |
| economy | `c6c71dddc30759e81199b4d5d0ebd6d0b589efcd9880c30cbee1de22b28e18f8` |
| balanced | `aecb3689728197c828726bbc5b3837e11923f3302166541566444413ad2e7264` |
| robust | `0a19d601b58ea2f4c8293c8414297ab5b927374faded0b3d9106b7a163a30b66` |

## 不传分类、保留原模型名时的原生行为

[独立对照程序](gh_defaults.py) 不改已有部署。运行 `python -B -m unittest survey.test_gh_defaults` 检查两条原始路径。正式报告生成时由现有的 Go、Node 版本执行 50 题对照，不启动容器，不请求主模型。

1. **查表。** [Go 入口](gh_luna.py) 把 RouteRequest.Classification 置空，由原版 [Table.Route](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/route.go) 在最后一条用户消息上调用 InferLabels，保留 unknown 难度。先使用正式适配时截出的 PR 正文，与使用 Vela 难度的排序比较。再把 P2 实际首条用户消息原封不动传入，隔离模板文本对标签的影响。每一步都在同一 OpenAI 候选池和仅 Luna 的候选池上分别运行。每个排名都核对原表里本标签下所有符合条件的候选顺序。50 题 × 2 种消息 × 2 个候选池，共 [200 行](awf_labels.csv)。
2. **探索。** [原版选择器](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy/adaptive-select.js) 构造挑战者名单时按 @ 前的基础模型名去重。正式组把三个档注册成三个逻辑名。对照在临时目录生成只改一行命名的驱动，三档使用同一基础名 openai/gpt-6-luna。两路均从 Medium 开始，按本轮 50 题的实际到达顺序重新调用上游代码。各自先选档，之后只查所选档位同题的固定档历史结果和费用。分歧后两路历史各自演进。见[逐步记录](awf_models.csv)。

两项都只解释研究适配对选档的影响。历史结果来自前一轮固定档，部分题的系统版本行不同。不能当作新增实测通过率，也不能把原模型名配置套在已用别名生成的反馈上继续计分。

## 逐题反馈与离线计时

[决策时间线](workflow.csv) 一行代表一次选档。编号从 1 开始，题目 index 从 0 开始。只对已经确认的反馈填入判分、费用、补丁摘要和结束时间。单独的 `feedback_received` 标记用于区分未确认与确实失败的情况。每行的 `prior_hash` 只使用前面的已确认反馈。公开脚本按收到的顺序独立重算这条链，核对开局时间、同题各次请求的档位和逐题账本。

计时程序可以在最后一次选择已经发出、最后一题还没有返回判分时复核所有选择。最后一题的当次判分不参与任何本次选择。中间缺失反馈、顺序错误或前缀摘要不符均会中止。计时结果以每次选择三次重复的中位数为准，详见 [进程复用实验](STREAMS.md)。
