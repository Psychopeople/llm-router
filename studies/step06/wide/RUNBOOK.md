# 24 题配对实验复现

本轮独立目录为 `step06-wide-20261213T1143Z`。按[五题复测的环境说明](../native/RUNBOOK.md)准备新的同名目录、网关源码副本、SWE 环境和离线数据集。工作机不保存上游密钥。加入 `studies/step06/wide`，连同 `live`、`pilot`、`native` 和 `holdout` 一起放在运行目录下。下列远程命令均从新建的独立运行目录执行。

## 分配

[镜像清单](inventory.json)记录分配前各机本地已有的镜像 ID，另列当时已在运行的题。过滤掉上轮 5 题和占用中的题，再按主机和仓库配额选取。仓库内按题号加固定前缀的 SHA-256 排序。同机交替先跑 P2 或 P3，每台各 4 次先跑。可在项目根目录执行 `python -m studies.step06.wide.cohort`，输出应与 [cases.json](cases.json) 一致。原始分配在推理前提交。

| 主机 | 仓库与题数 |
|---|---|
| llm-router-1 | Astropy 5，scikit-learn 3 |
| llm-router-2 | SymPy 7，Pylint 1 |
| llm-router-4 | Sphinx 5，Pylint 3 |

## 生成与评测

1. 只在各自的独立部署目录里将 `wide/cases.json` 复制为 `pilot/cases.json`，供复用的入口与判分程序读取。不要覆盖仓库里的原始五题清单。网关机运行 `python wide/run.py gateway`。分发生成的 `manifest.json`，将工作机回环地址的 23677 端口通过 SSH 转发到网关机同一端口。
2. 在离线 SWE 环境中执行 `python wide/run.py pin --host HOST` 与 `python wide/run.py prepare --host HOST`。核对每台的 8 个镜像、基础提交、依赖和官方执行器设置。用 `python wide/reference.py` 从两个数据源读取题面和提交，保存标准输出最后一行 JSON。三台返回值必须相同，将其中一份保存为 `snapshots/reference.json`。
3. `python wide/run.py run --host HOST --jobs 2` 会产生真实推理费用。同一题的两个版本串行执行，每次启动全新容器，会话独立。只向 P3 的系统模板追加 [DevSkills 适配文本](../live/prompts/devskills.txt)。保留官方工具格式、并行工具调用、默认的 3 次连续格式错误限制。每次最多 30 步、1,800 秒、0.10 美元，单次输出上限 16,384 tokens。按同一个 v2 路由策略决定每步的思考强度。
4. 在另一个进程执行 `python wide/run.py score --host HOST --jobs 1`，标准输出与错误流写入 `logs/score.log`。官方 SWE-bench 5.0.2 在同一镜像 ID 的新容器中测试每个非空补丁。空补丁计未通过，保留其生成成本。若需要加速 1 号机的 Astropy 队列，可在至少 4 个完成的补丁待测时执行一次 `python wide/backfill.py llm-router-1`。该进程从队尾取任务，在独立目录调用相同判分函数。它只发布主队列尚未领取的结果。若主队列赶上，主队列继续负责该项。
5. 全部生成结束后在网关运行目录创建 `fleet/finished` 结束网关并关闭转发。判分完毕后执行 `python pilot/recheck.py HOST`，重新解析官方日志并核对补丁摘要、测试 ID 与通过状态。

## 连接故障恢复

本轮三台生成进程曾同时因 SSH 连接丢失退出，官方判分进程继续运行。仅在确认原生成进程已退出且日志为连接错误后，使用 `python wide/resume.py HOST 1`。原日志保存在 `logs/run.log`，退出码保存在 `logs/run.exit`。恢复日志使用 `logs/resume1.log` 和 `logs/resume1.exit`。恢复入口只归档没有预测、结果和判分的连接错误轨迹，在新会话和新容器中从头运行未完成项，已完成的补丁不重跑。不要同时启动多个恢复进程。

本地快照保留每台机器的 `interrupted` 子目录。审计时将其中的请求逐个与网关匹配。若传输失败但已有网关回执，该回执也计入本轮总消耗。未收到网关回执的中断行将费用留空，无法据此推断上游实际账单。受影响的题仍纳入完整配对主分析，另对完全没有中断记录的题进行敏感性分析。

## 离线核对

按[五题复测](../native/RUNBOOK.md)的布局，在本地忽略目录 `experiments/step06-wide-20261213T1143Z/snapshots` 内放入网关和工作机的清单与证据。各工作机需包括独立部署里的 `pilot/cases.json`。根目录放入上文的 `reference.json` 和官方 `swebench.yaml`。原始轨迹、题面与补丁不提交。

从项目根目录运行以下命令。第一条命令要求输出目录尚不存在。

```sh
python -m studies.step06.wide.audit experiments/step06-wide-20261213T1143Z/snapshots NEW_OUTPUT
python -m studies.step06.wide.compare NEW_OUTPUT/episodes.csv
python -m studies.step06.wide.view NEW_OUTPUT
python -m studies.step06.wide.compare --pilot studies/step06/native/episodes.csv
python -m pytest -q studies/step06
```

逐请求核对模型、用量、进度、工具动作和提交顺序。费用按实际 token 回执和项目统一单价估算。每百万 token 的普通输入、缓存读取、普通缓存写入、长缓存写入和输出分别计 $0.10、$0.01、$0.125、$0.25 和 $0.50。CSV 的 `nano` 单位是十亿分之一美元。推理 token 已含在输出里。结果不含机器开销，不能视作供应商账单。

节省率为 `1 − P3 总费用 / P2 总费用`，通过率差为 `P3 − P2`。按题成对有放回抽样 20,000 次，随机种子 20261213，报告 2.5% 和 97.5% 分位数。精确双侧 McNemar 检验只使用通过状态不同的配对。按题比较费用高低另用双侧符号检验。逐一去掉单题或仓库时，输出列表依次为节省百分比、通过率差百分点。仓库和执行顺序分组仅用于诊断。
