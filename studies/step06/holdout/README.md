# Step 06　36 道新题的四组复验

> 本页历史实验使用 `legacy`。新实验在网关生成清单时选择 [提示词版本](../live/PROMPTS.md)，所有节点沿用该清单。

[本轮结果](RESULTS.md) · [原 18 题开发集](../live/RESULTS.md) · [冻结分组](allocation.json) · [题库元数据](population.csv) · [核算表](evidence/)

## 要验证什么

在另一批题上重新测量补丁预览、搜索工具提示及其组合。每组与**同批题的基线**配对比较。跨轮看节省率和通过率差的变化。两轮仓库不同，直接比较两批的绝对费用或通过率会混入题目难度。

| 组别 | 模型收尾时看到的要求 | 工具探测和提示 |
|---|---|---|
| base | 分开导出、查看、提交 | 关 |
| review | 可合并导出与查看，仍需核对并自行提交 | 关 |
| tools | 同基线 | 开 |
| both | 同预览组 | 开 |

[预览](../live/review.py)允许模型把导出和查看写进一条命令。只有符合安全条件的单独导出才由执行器附上完整内容，统计时区分这两种路径。[搜索提示](../live/search.py)在开始时探测 rg、grep 和 find，确认缺少 rg 且有替代工具时才给提示。两项均沿用上轮实现，未改生产默认值、路由或缓存。

## 选题与顺序

1. 从 SWE-bench Verified 测试集的 500 条记录出发。按本地和五台服务器能核对的实验记录、任务分配和其他实验预留清单，合并排除 200 个不同 ID，含上轮全部 18 题。只列在全量候选目录里的题不算做过。这里的未见限于可核对的项目记录，无法判断模型训练数据。
2. 固定 Django 3.2 和 4.1 各 8 题，SymPy 1.5 共 8 题，Matplotlib 3.5 和 3.6 各 4 题，Requests 共 4 题。在每个分组内按 `SHA256("step06-holdout-20261213/" + 题号)` 升序取足。选题不读标准补丁、测试结果或模型轨迹。覆盖四个新仓库，比例不代表全部 500 题。
3. [分组脚本](select_cases.py)和分配表在模型运行前提交于 `3c3896c`。每四题轮换四种执行顺序，每组在四个位置各出现 9 次。请求表的 `receipt_order` 是网关写入回执的顺序。复算会按题核对各组首次运行的先后，允许不同题的请求交错。[选择测试](test_selection.py)使用完整题库元数据重现集合和顺序，并与上轮核对。
4. 同题四组始终在同一台机器从新容器和新会话开始。分配表的 host 表示逻辑批次。因磁盘容量，Matplotlib #23412、#22871、#24149 在生成前分别整题移至 llm-router-1、2、4。随后 #24570、#24627 在生成前整题分给空闲的 1、2 号机。[最终机器映射](audit.py)按题核验，四台按编号分别承担 10、10、7、9 题。没有替换题目。

## 固定条件和计费

沿用冻结的 Step 04 运行环境和 [Step 06 在线执行器](../live/README.md)。模型为 `gpt-6-luna`，策略为 `auto-progress` v2，使用原生 bash，关闭慢路径、观察遮蔽和交接。每次最多 30 步、1,800 秒和 0.10 美元，连续格式错误上限 2 次，单次输出上限 16,384 token。策略固定，推理档位、缓存命中和生成轨迹可以自然变化。网关不公开任何测试目标。工作目录检查允许使用原生测试运行器且没有 pytest 的官方镜像，保留原镜像并核验代码起点、解释器和镜像 ID。

- [网关](serve.py)在 deepswe 运行，回环端口通过 SSH 转发。生成机和判分进程不接收上游密钥。核对 [冻结哈希](../live/design.py) 以及上轮模型、系统提示、任务模板、工具接口、限额、策略和价格配置。所有生成请求从一开始就使用短连接。
- [工作进程](worker.py)使用 mini-swe-agent 2.4.6、SWE-bench 5.0.2、LiteLLM 1.113.2、datasets 5.2.0。每台先做一次独立容器探测。按 `allocation.json` 的逻辑 host 筛选，再按从 0 开始的索引调用 `python holdout/worker.py run <host> <索引...> --jobs 1`。判分使用同参数的 `score`。依赖原冻结快照、对应镜像、已缓存数据、清单和运行环境，运行模型会另行计费。
- [计费](../live/recheck.py)以每次真实回执为准，按项目价表折算美元。每百万 token，未命中输入 0.10，缓存读 0.01，普通写入 0.125，长时写入 0.25，输出 0.50。推理已含在输出。表中 nano 列除以十亿得美元。未使用任务预算或路由预估价替代实测用量。未与供应商账单核销，不含计算机和容器成本。
- [官方判分](../live/grade.py)要求补丁与轨迹一致、镜像匹配，且修复与回归测试全部通过。上限和空提交均算失败。只有确定无回执的连接中断允许单独补齐。重复测试不重复计入生成和通过数。[额外核验](verification.py)比较补丁、脚本和完整判分，记录原始日志中的证书校验错误，不自动修正成绩。

## 如何复核

在仓库根目录使用 Python 3.11 或更新版本。前两条命令不依赖模型、Docker、密钥或私有快照。测试命令需要 pytest。

```powershell
python -m studies.step06.holdout.stability
python -m pytest -q studies/step06/holdout
```

[稳定性复算](stability.py)逐条核对两轮的请求、费用、判定和配对，重建汇总并校验冻结题号。同轮按仓库分层有放回地抽整题，四组共用抽样索引，20,000 次，种子 61213。跨轮分别独立重抽后计算本轮减上轮的效果差，种子 61214。报告百分位 95% 区间。通过率另给双侧精确 McNemar 检验。剔除仓库或最大节省题仅用于敏感性分析。区间反映给定仓库配比下的题间差异，无法估计同题多次生成的方差。

本机保有完整快照及独立复解析结果时，以下命令会写入一个新目录。运行前确保目标目录尚不存在。

```powershell
$run = 'experiments/step06-holdout-20261213T0735Z'
$src = "$run/snapshots/final"
$parsed = "$run/parse/final/parsed.json"
$dest = "$run/rebuilt"
python -m studies.step06.holdout.audit $src $dest
python -m studies.step06.holdout.stability $dest
python -m studies.step06.holdout.verification $src $parsed "$dest/verification.json"
python -m studies.step06.holdout.view $src $parsed $dest
```

独立复解析时，[reparse.stage](reparse.py)只提取非空提交的补丁、测试输出和标识摘要。在另一台机器的 SWE-bench 5.0.2 环境执行 [crosscheck.py](../live/crosscheck.py)，再把生成的 `parsed.json` 与原机判分逐项核对。此步骤没有再次运行模型或测试套件。Git 保留脱敏统计表和复算脚本，原始轨迹、补丁与测试输出只在专用实验目录保存。
