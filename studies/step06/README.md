# Step 06　离线分析和复核

[实验结论](RESULTS.md) · [分组汇总](evidence/groups.csv) · [Sphinx 复测摘要](evidence/drafts.json)

本目录只分析归档。不会导入运行中的路由、缓存策略或训练代码，不修改默认提示词，不发送模型请求。分析与复核使用 Python 标准库，在 Python 3.13.14 上验证。运行测试另需 pytest。

## 打开交付包

解压 `step06-audit.zip`，直接打开顶层 `index.html`。页面不需要服务、模型或网络。顶部可切换实验组。费用滑块只调整自动展示补丁的假设。展开费用分布可查看缺失搜索工具的测算。下方可按题号、结果或信号过滤，并查看具体步骤。

在解压根目录运行以下命令，使用包内代码从脱敏记录重新生成各表和页面并逐字节核对。该操作不写入报告，成功时打印 `VERIFIED` 和记录摘要。

```powershell
python -B -S -m studies.step06 verify --folder .
```

| 文件 | 用途 |
|---|---|
| `records.json.gz` | 规范化原始特征，含公开题号、实验编号、计量、信号、请求摘要及复测摘要，不含命令、原始对话、补丁正文或访问凭据 |
| `summary.json` | 每个范围的费用、信号、互斥分类、组合估算、题目重抽样和旧版汇总 |
| `calls.csv` | 90 条整题轨迹和 426 条分支共 4,714 次请求。用 `id + step + attempt` 定位，`request_digest` 对应原始请求编号的 SHA-256 |
| `groups.csv` | 5 个样本范围和 16 个实验组。范围之间有包含关系，不能跨行直接合计 |
| `legacy.csv` | 老版 488 条有价回执，`streak` 为连续格式错误次数。4 条缺价请求单列于汇总 |
| `studies/step06/` | 同版本源代码、核算说明、测试和冻结的证据表 |
| `SHA256SUMS` | 包内其余文件的 SHA-256，路径相对解压根目录 |

代码固定规范化记录的 SHA-256 为 `54b87f9b0d54a8e012132526d712dff7774b21e42e6ea30bd8ceb13b99c60bf2`，对未压缩的排序 JSON 计算。摘要只用于核对这批数据。离线复算无法替代从原始实验重新提取或在容器中重新判分。

## 从实验原件重建

在 `agent-router` 仓库根目录运行。默认读取 `experiments/`，输出使用新的空闲路径。`fetch` 是唯一调用 SSH 的子命令。已有元数据时只需执行 `build`，每次构建完成自动复核。

```powershell
$py = ".venv/Scripts/python.exe"
$homeDir = "experiments/step06-execution-20261213"
& $py -B -S -m studies.step06 build --metadata "$homeDir/branches-b.jsonl" --folder "$homeDir/rebuilt"
& $py -B -S -m studies.step06 verify --folder "$homeDir/rebuilt"
& $py -m pytest -q studies/step06
```

本地没有分支元数据时，以下命令将 [observations.py](observations.py) 通过标准输入发到 `deepswe`，使用 `python3 -B -` 只读提取本地账本中 142 个已完成干预点的结构化信号。仅在本地写入新文件。将 `build` 的 `--metadata` 改成这个新路径即可。

```powershell
& $py -B -S -m studies.step06 fetch --metadata "$homeDir/branches-new.jsonl"
```

原始实验来自以下目录。分支原件位于服务器 `/root/workspace/` 下同名训练目录，训练账本使用本地 `effort-expand-20261212T1240Z/dataset`。

| 范围 | 目录名 |
|---|---|
| 整题实验 | `step04-mini-6x5-20261212T0750Z`、`step04-v2-12x2-20261212T1044Z`、`step05-cache-20261212T1416Z` |
| 分支 | `effort-train-20261212T1109Z`、`effort-expand-20261212T1240Z` |
| 老版及协议校准 | `verified-10x5-20261211T150214Z`、`calibration-2x2-20261212T0513Z` |

`main` 包括两批 Step 04 和 Step 05 的 base、lean、located、mapped。`supplement` 是 guard 和 confirm 全组。`full` 合并这两者。`prior60` 是 Step 04 v2 加 Step 05 六组。`branches` 只含干预开始后的分支。接口冒烟、环境探测、单独的回放和重复判分未计入整题费用。

## 核算规则

1. [records.py](records.py) 对齐网关、模型尝试、工具调用、进展、工作区版本、最终补丁和官方结果。校验请求唯一性、补丁字节、警报与已知总额。整题无提交按未解决计。分支另按干预点、档位、请求摘要、步号、补丁摘要和判分账本核对。
2. 计量单位 `nano` 为十亿分之一美元。普通输入每 token 100，读取 10，短写 125，长写 250，输出 500。长写从总写入中拆出，推理已计入输出。`usd` 为当次历史估价，空值代表未知。工具用时、网关用时和采集用时可能重叠，单位毫秒。老版 `old_nano` 用原价，`nano` 用当前实验价表重算。
3. [observations.py](observations.py) 用窄范围命令匹配识别单独导出、补丁查看和提交。整题另核对原始输出摘要、显示完整性和搜索错误。`family` 只按常见命令特征描述用途，不能证明命令只读。复合命令若包含搜索可能归为搜索。分支缺少完整工作区与搜索复核，相关估算留空。
4. [analysis.py](analysis.py) 每次请求只进一个 `bucket`。`flags` 可重叠，不能把各信号金额累加。`prefetch` 是独立导出后紧跟的查看，`strict_preview` 还要求显示完整、内容与终稿一致、下一步提交。`same_preview` 区分上一轮已经展示的情况。`first_pass` 要求当前有修改路径、检查记录、当前工作区版本受测、退出码为零和通过状态。
5. `rg_fallback` 标记只有缺工具诊断且下一步改用 grep 正常返回非空输出的首个请求。`rg_same_pattern` 还要求首个搜索表达式相同。`search_estimate_nano` 将第二次输入与第一次非推理输出相加。`rg_fallback_nano` 则是首个请求整笔费用。组合测算对每个搜索请求对占用的两个位置检查重叠，每对只计少发一次。
6. 以整题为单位在仓库和实验组组合内有放回重抽，四层分别有 3、6、3、6 道题，种子 60261213。保留同题所有实验组，以费用总和的比值取分位点。详情见 `summary.json` 的 `sensitivity`。分析只描述历史费用和明确假设下的机会，未经新策略随机对照。

## 可选的草稿复测

仅在原评测环境使用 [drafts.py](drafts.py)。它依赖预装的 SWE-bench、Docker、原实验文件和固定镜像。普通 `verify` 与 `build` 不会启动容器。下面的命令明确启用桥接网络，因原测试访问外部图片。禁网诊断的结果不纳入报告。

```bash
python -B -m studies.step06.drafts --network bridge experiments/step05-cache-20261212T1416Z/runs mapped/final lean/final mapped/18 mapped/24 lean/20
```

复测仅接受预先核验的镜像、脚本及补丁摘要，不执行模型生成的 shell 命令，不挂载宿主目录。两份终稿需与原报告匹配。第 21 步补丁与 mapped 终稿摘要相同，共用同一判分。测试日志包含运行时间，新的日志摘要可能不同。
