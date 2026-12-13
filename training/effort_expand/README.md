# 单步思考强度选档器 · 扩充训练数据

本轮在同一个 `gpt-6-luna` 模型上做低、中、高三档对照，沿用 [原试训](../effort_pilot/README.md) 的 14 项历史特征、三组 CatBoost 随机种子和选档阈值。选档器在 CPU 上离线运行，线上网关和默认策略保持原样。

[查看实测结果](RESULTS.md) · [预先确定的实验安排](notes.txt) · [抽样清单与预算](design.py)

## 先看数据

完整结果目录为 `experiments/effort-expand-20261212T1240Z`。解压离线包后，用该目录的解压路径代替下文的 `$root`。

| 文件 | 用途 |
| --- | --- |
| `index.html` | 双击打开中文报告。按仓库或题号筛选，检查三档有分歧和同档结果翻转的例子 |
| `results/run_1/train.csv` | 每行一条带官方结果或空提交标记的训练分支，含特征、执行次序、费用与权重 |
| `results/run_1/validation.csv` | 按完整任务隔离的独立验证分支 |
| `results/run_1/decisions.csv` | 每轮的三档实测结果、原版和扩容模型实际选择及其表现 |
| `results/run_1/choice_reasons.csv` | 按题、按仓库交叉验证和独立验证的选档依据，每个模型对每个不同状态只计一次 |
| `dataset/pilot.json`、`dataset/train`、`dataset/validation` | 原始训练分支，以及按新题逐个导出的配对数据和请求计量 |
| `dataset/diagnostics` | 中档主轨迹的费用凭据、工具超时和环境摘要，供独立审计 |
| `results/run_1/training.json` | 训练输入摘要、运行库版本、分组交叉验证、推理耗时及模型文件摘要 |
| `results/run_1/final_info.json`、`quality.json` | 验证结果、重复性、费用汇总及调用对账 |
| `results/bench.json` | 逐个新状态重建特征并测量 CPU 决策耗时，包含模型文件摘要 |
| `results/primary_32` | 仅用主批次和原试训数据拟合的独立版本，便于与后续扩充分开比较 |
| `figures` | PNG、PDF 和 LaTeX 引用片段 |

`first_input` 标识同一任务上的相同决策输入。一个状态可以有两轮，每轮包含三行。训练时每道题等权，先均分给题内各个状态，再均分给重复轮次和档位。CSV 的 `weight` 在每题内总和为 1。原始记录中的 `episode` 标记和题号用于分组，不进入模型。后续工具超时、费用、是否提交和官方测试结果仅供分析或充当标签。只有 [FEATURES](../effort_pilot/runtime.py) 指定的 14 列参与当前状态的预测。

在仓库根目录或离线包根目录运行 `python -m training.effort_expand.training_stats`，可以按原试训、本次新增和合并训练集查看不同状态数、三档结果分歧、重复命令与测试失败的覆盖情况。统计只用训练表和已导出的主模型。输出末尾列出主模型决策树使用低档和高档标记的次数。中档的两个标记均为零。某个标记在对应模型里一次都没用到时，该档预测与中档完全相同。使用次数不能衡量效果大小。

## 使用导出的模型

仓库中的 `checkpoint` 包含轻量权重和一条开发集特征。以下命令在仓库根目录运行，只需 Python 标准库。输出是针对示例状态的决策，完整验证结论见结果文件。

```powershell
$cpDir = "training/effort_expand/checkpoint"
python -m training.effort_pilot.runtime --weights "$cpDir/router.json" --state "$cpDir/example_features.json"
python -m training.effort_pilot.contrast_runtime --base "$cpDir/router.json" --overlay "$cpDir/deltas.json" --state "$cpDir/example_features.json"
```

主模型分别预测通过概率和后续费用。差值模型直接预测低、高档相对中档的通过率变化，费用仍由主模型估计。两种模型均保留与最佳预测质量相差最多 2 个百分点的候选。中档入围且切换预计节省不超过 5% 时，继续使用中档。

`choice_reasons.csv` 中的 `scope` 分别为 `task`、`repository` 或 `validation`。`measure` 标明预测通过率或相对中档的差值。`spread` 是三档预测值的极差。`eligible` 列出质量达标的候选，`cheapest_eligible` 为其中费用最低的一档。`saving_vs_medium` 是该档相较中档的预计节省比例。`reason` 记录最后选档依据。以上数字来自选档前的预测，实际表现另见 `decisions.csv`。

## 直接用 Git 仓库重训

[训练表](data/train.csv) 已随代码保存，包含 38 道题的 330 条训练分支，与离线包中 `run_1/train.csv` 逐字节相同。独立验证题只保存在实验目录和离线包里。安装[固定版本依赖](../effort_pilot/requirements.txt) 后，在仓库根目录执行以下命令，输出位置应为尚不存在的目录。

```powershell
python -m training.effort_expand.matrix --out_dir experiments/rebuilt-effort
```

该入口只使用仓库中的训练表，重算题内权重，重新拟合两个模型，并检查输出与已发布权重是否完全相同。交叉验证、官方判分凭据和逐次计量的核对方法见下节。

## 离线检查与重训

在仓库根目录执行。使用离线包时可以从包的根目录执行同一组命令，将 `$root` 设为当前目录的绝对路径。验证脚本不需要网络、凭据或 Docker。

```powershell
$root = "experiments/effort-expand-20261212T1240Z"
$run = "$root/results/run_1"
python -m training.effort_expand.assessment --root $root --out_dir $run --verify
python -m training.effort_expand.quality --root $root --out_dir $run --verify
```

重新拟合需要 Python 3.12 和 [训练依赖](../effort_pilot/requirements.txt)。另选空目录保存新结果。两个评估命令只读取已采集记录，不调用模型服务。生成图表时使用系统中文字体，需要时用 `--font` 指定字体名。

```powershell
$again = "$root/results/reproduction"
python -m training.effort_expand.experiment --root $root --out_dir $again
python -m training.effort_expand.assessment --root $root --out_dir $again
python -m training.effort_expand.quality --root $root --out_dir $again
python -m training.effort_expand.report --root $root --out_dir $again --output "$root/reproduction.html"
python -m training.effort_expand.plot --folder $again --output "$root/reproduction_figures"
```

要单独复现主批次，给 `experiment` 命令加上 `--primary-only` 并选用新的空输出目录。评估和核对命令会从该目录的训练记录识别范围。附加批次的仓库和采样时机同时变化，整套模型在两批验证题上的表现见 `final_info.json` 的 `cohorts`，两批结果之差不能单独归因于步数。

训练入口只读取原试训数据、计划文件和 `train` 子目录。它对每个任务、每个仓库分别做整组留出，之后使用全部训练题拟合。评估入口核对模型、训练数据、留出折及文件摘要后才打开 `validation`。验证脚本可重算费用、预测、分组指标和统计量。原始对话和补丁只保留在实验服务器，因此离线包无法重新执行官方测试。

## 数据由来和边界

1. `design.py` 排除已经使用的 29 道题，预先指定任务与验证槽位。每个新仓库的第 3 和第 6 个槽位留作验证。预备题只用于处理环境不合格的候选。
2. `preflight.py` 校验镜像、公开测试和网络隔离。`live.py` 让中档完成前两个动作并保存状态，再在第 4 至 7 个动作后根据已发生的编辑、检查或错误等信息保存第二个状态。提交过早时如实保留可观察状态。
3. 每道题预先指定一个状态重复采样。每一轮的三档分别从同一快照和完整对话出发。每个分支仅在下一步使用指定档位，随后都切回中档。三档轮换执行顺序。不同会话键无法保证上游缓存完全隔离。
4. `ledger.py` 对齐请求、实际回报、档位、历史、快照摘要和用量。首请求去除思考强度与会话键后的正文必须相同。主轨迹费用计入采集总成本，策略比较只计算干预开始后的费用。
5. `score.py` 用 SWE-bench Verified 官方流程逐题评测不同补丁。空提交按失败处理。评测基础设施出错会中断流程。工具执行期间的超时独立统计，不直接决定官方标签。
6. 对未自带 pytest 的 SymPy 采样镜像，`probe_env.py` 在隔离容器的临时探针目录加入按 SHA-256 固定的 pytest 7.4.4 及五个依赖，保存快照时一并封存。官方评测沿用原始镜像和原生测试命令。pytest 仓库自测可能把子进程的“没有测试”写入输出。`review.py` 仅在外层完整执行、对应测试的断言失败与官方结果逐项一致、且警告全部来自子会话时，保留官方失败标签并记录复核摘要。
7. `extension.py` 的补充批次在主批次采集期间预先写定，先汇总已产生的调用量与费用，再按剩余空间激活。额外两组仓库在第 6 个动作后和第 9 至 12 个动作之间采样。最多共 5,000 次请求，估算费用上限 3 美元，提前预留 0.10 美元。每次无用量的拒绝请求额外预留 0.10 美元，预算预留不计入实测估价。
8. `interrupt.py` 只接受首轮尚未配齐且尚未评测时，最后一次请求为无用量 HTTP 400 的记录。原题和候补共用同一预分配位置，原题不产生解题标签。原题逐次调用、估价与缺失标记保存在候补数据的 `generation.interruptions`，在总计中只计一次。
9. `retire.py` 只有在核对逐题导出或经复核的中断记录、镜像拉取凭据、原有库存和容器占用后才清理本次新拉取的镜像。`diagnostics.py` 只导出结构化诊断数据。服务器使用冻结的 `4f60471` 版网关和基准脚本。重新采样会产生额外推理费用。

本试验测量同一状态下单次换档的后果，同题的重复观察彼此相关。任务级自助抽样区间只描述本批题的波动，不能视为在全部仓库上通过的回归检验。验证题来自 SWE-bench Verified 测试划分，训练题也来自这一划分。后续正式基准评估应排除全部接触过的题。[排除清单](data/exclude_issues.txt) 逐行列出已知的 75 个 `instance_id`，覆盖此前记录的 29 题、此次完成的 44 题和两道中断题。发布脚本会根据计划和实际采集记录核对清单。
