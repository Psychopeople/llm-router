# 自适应思考强度试训

这套代码用已有的单模型执行记录训练一个小型选档器。主模型保持 `gpt-6-luna`。选档器单独运行，未改动线上网关、规则或默认档位。

## 直接用 Git 中的两版模型试一次

在仓库根目录运行以下命令即可，无需联网或安装训练库。两个命令输入完全相同的 14 项历史特征。`checkpoint/P08.json` 是开发集中的示例。第一次应得到 `medium`，第二次应得到 `high`。这只能检查模型是否正确加载。实际评估值来自逐题或按仓库留出的模型。

```powershell
$cpDir = "training/effort_pilot/checkpoint"
python -m training.effort_pilot.runtime --weights "$cpDir/router.json" --state "$cpDir/P08.json"
python -m training.effort_pilot.contrast_runtime --base "$cpDir/router.json" --overlay "$cpDir/deltas.json" --state "$cpDir/P08.json"
```

主模型分别预测通过概率和剩余费用。第二版沿用主模型的费用预测，把质量目标改为同一状态下低档与高档各自相对中档的得分差。`delta_vs_medium` 为概率差的估计值，正值表示可能改善。该试验在发现主模型对全部留出点都选中档后增加。详见 [补充试验说明](contrast-plan.md) 和 [实测结果](RESULTS.md)。

## 先看什么

- 本地结果目录为 `experiments/effort-train-20261212T1109Z`。直接打开其中的 `index.html` 即可切换验证方式、查看实测费用和留出预测。页面不请求外部资源。
- `results/run_1/router.json` 是用全部开发分支重新拟合的模型。它和 `runtime.py` 可以离线使用。模型文件仅适合试验。
- `results/run_1/decisions.csv` 给出未参与该折训练的题上选了哪一档。评估用这张表，不能拿重新拟合模型在训练集上的预测报告收益。
- `results/run_1/comparison.csv` 记录逐题留出和按仓库留出的汇总。前者每次留出一整道题，后者将两个项目互换为训练集和验证集。
- `results/paired_1/deltas.json` 搭配 `results/run_1/router.json` 即可执行补充模型。Git 中的 `checkpoint/deltas.json` 省去了多余空白，树参数相同。
- `results/holdout_final` 另含 12 道题的固定中档预测误差。只有中档观测，无法用它证明动态策略优于固定中档。
- `notes.txt` 保留最初的采样意图和费用限制。每个决策点三条分支，只有下一次有效动作的思考档位不同，后续全部回到中档。格式错误重试保持该步的档位。

## 使用已训练的权重

在仓库根目录运行下列 PowerShell 命令。只需要 Python 3.11 或更高版本，无需安装 CatBoost、提供密钥或连接服务器。使用解压后的结果包时，将 `$run` 设为 `"."`，并在包含 `training` 的目录运行。

```powershell
$run = "experiments/effort-train-20261212T1109Z"
$model = "$run/results/run_1"
python -m training.effort_pilot.verify --root $run
python -m training.effort_pilot.runtime --weights "$model/router.json" --state "$model/example_features.json"
```

在程序中复用同一个对象，加载模型的时间不计入每次决策。

```python
from training.effort_pilot.runtime import Router
from training.effort_pilot.prepare import features

router = Router("results/run_1/router.json")
# history 和 actions 只含已完成的步骤。meter 对应上一次请求。
decision = router.recommend(features(history, actions, meter))
print(decision["suggestion"], decision["estimates"])
```

`p_solved` 表示从同一状态选这一档，随后一直用中档时，最终提交通过官方评测的估计概率。小样本下概率未经校准。`remaining_usd` 是同一条件下从这一步到结束的估计费用。首个请求没有历史信息，不在试训范围。不能把这个模型直接接成每一步的闭环控制器。

## 输入与学习目标

| 输入 | 含义 |
| --- | --- |
| `steps_left`、`budget_used_fraction` | 剩余请求和已用预算占比，试训按每题 30 次调用、0.10 美元配置 |
| `recent_observations`、`repeated_in_last_four`、`recent_errors` | 连续查看、重复命令和近四步错误次数 |
| `file_count`、`edits`、`steps_since_edit` | 工作区涉及文件数、修改次数和距最近一次修改的步数 |
| `test_passed`、`test_failed`、`last_step_test`、`log_covered` | 前缀测试状态、上一步是否执行检查、覆盖计数的 log1p |
| `log_previous_tokens`、`previous_cache_fraction` | 上一轮输入与输出总 token 的 log1p，以及缓存读取比例 |

上述 14 个特征配上代表低档和高档的两个指示变量。中档的两个指示变量均为零。每次计算三种候选。题号、仓库名、文件路径、规则建议、当前调用回执和官方判分不进入输入。

- 分类器预测最终通过，回归器预测剩余费用，按任务等权训练。CatBoost 使用深度 3、50 次迭代，种子为 17、29、43，对三个模型的预测取均值。如果训练折只有一类结果，分类头改用按题数平滑的常数。
- 同时比较带档位交互项的逻辑回归与岭回归、固定低中高档、原 v2 的对应步骤建议。三种固定策略也只改变该步骤。三档预测只是候选，人工设定的选择条件要求通过概率离最高值不超过 2 个百分点，且中档合格时切档须预计节省超过 5%。这些阈值尚未在独立三档实验验证。
- 同题所有状态和分支整组留出。通过点数与按题平均的通过率是两种统计量。前者每个决策点一票，后者先算每道题内通过比例，再给每道题相同权重。
- 每个点每档只运行一次。测到的是一次单步干预后的真实结果。相邻状态、生成波动、服务方缓存和执行顺序都会影响观察，不能由此推断整题策略收益。

## 不调用大模型，复现训练

建议单独使用 Python 3.12 虚拟环境。安装指令只涉及离线训练依赖。以下命令使用已判分的 `triples.json`，不会启动采样。输出目录必须不存在，以免覆盖历史结果。

```powershell
python -m venv .venv-effort
$py = ".venv-effort/Scripts/python.exe"
& $py -m pip install -r training/effort_pilot/requirements.txt
$run = "experiments/effort-train-20261212T1109Z"
$dst = "$run/results/reproduced"
& $py -m training.effort_pilot.experiment --data "$run/dataset/triples.json" --out_dir $dst
& $py -m training.effort_pilot.portable --root $run --folder $dst
& $py -m training.effort_pilot.audit --data "$run/dataset/triples.json" --folder $dst
& $py -m training.effort_pilot.verify --root $run --folder reproduced
& $py -m training.effort_pilot.plot --folder $dst --output "$run/figures_reproduced"
```

要复现补充试验，保留已有的 `results/run_1`，执行 `& $py -m training.effort_pilot.contrast --root $run --out_dir "$run/results/reproduced_pair"`。它复用主模型留出折的费用预测，仍然不会调用大模型。

只给冻结特征时，`portable` 计时从已有特征开始。额外指定 `--source` 和原始六题实验目录时，还会核对历史、重建特征，单独计量特征提取与选档总耗时。完整报告使用后一种计时，排除文件读取、网关排队、网络和推理服务等待。绘图使用系统中文字体，可用 `--font` 指定已安装的字体名。

## 数据如何得到

1. `prepare.py` 对照 `pilot-points.csv`、`branch-plan.csv` 与六题记录，冻结动作之前可见的输入。两张 CSV 是实验前的计划。`ledger.py` 将实测记录逐行回填到独立的 `dataset/branch-results.csv`，保留原有运行顺序，`trace_ref` 指向 `triples.json` 中的回执。服务端提供了模型名，未提供可核验的模型修订号。
2. `restore.py` 校验已审阅的固定队列摘要，在禁网、无宿主挂载的 SWE-bench 容器内重放前缀，匹配代码版本、命令返回码和公开测试记录。临时路径、计时等会使部分原始输出不同。模型看到的历史采用原始归档。每个分支独立还原并校验相同快照。
3. `collect.py` 负责有限调用，每点轮换低中高顺序。`wire.py` 核对实际发往上游的请求。首请求去除档位和缓存会话键后摘要必须相同。每个分支使用不同缓存会话键，关闭配置更新重放。不同键不能保证服务端完全隔离缓存。
4. `grade.py` 按题和补丁精确摘要去重，非空补丁用 SWE-bench Verified 官方流程执行。无提交记未通过。基础设施失败不能当作负样本。`export.py` 复算缓存、生成和重试费用，三档齐全才导出。
5. `medium.py` 用旧实验中两条全中档轨迹的每个非首步训练历史对照。`holdout.py` 只在另外 12 道题上评估固定中档条件下的预测误差。该批记录不参与拟合或调参。

原始环境基于提交 `4f60471`，六题来源为 `step04-mini-6x5-20261212T0750Z`，12 道独立题来源为 `step04-v2-12x2-20261212T1044Z`。这六道题和上述已查看的验证结果都属于开发证据，后续正式测试需要新的未见任务。重采样会产生额外调用和费用，离线复现无需重采样。

## 检查输出

`verify.py` 不依赖训练库，逐点校验冻结输入、三个档位、后续档位、请求唯一性、费用、判分绑定、验证分组和训练后权重的数值一致性。它验证的是导出记录之间的一致性，无法代替重新执行官方测试。网关请求和真实补丁的对齐在采集端完成。原始工具输出、完整代码轨迹、私有网关配置和密钥不随结果包分发。
