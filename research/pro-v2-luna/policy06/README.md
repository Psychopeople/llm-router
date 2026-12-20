# 实验 006 · C 和 E 的同题对照

研究问题是简单的单批错误升档能否复现原 Session Policy 的表现，以及更细的错误识别能否减少无效升档。比较双方在同一题的独立生成与官方首判。每组每题一次，配对单位是题，主指标为 50 题通过数和已计价的模型总费用。

## 预设策略

| 项目 | C | E |
|---|---|---|
| 首次请求 | Low | Low |
| 工具观察 | [004 原始识别器](../dynamic/evidence.py) | 先运行同一识别器，再运行 [refine.py](refine.py) |
| 升档 | 上一批至少一个 `error`，升一级，最高 High | 原 [Session Policy](../dynamic/router.go) 在原有相邻候选中计算效用 |
| 降档 | 无 | 原逻辑在可信测试通过、整批无失败时开放降档候选 |
| 重试 | 格式重试沿用档位，不重复消费旧批次 | 同左 |
| 外部调用 | 无额外模型 | 每题独立 Go 进程，无额外模型 |

C 的“错误”沿用 004 的定义，不等于所有非零退出。缺失的工具、无法确认的结果、明确的简单空搜索沿用原来的独立标签。E 仅对原识别器给出 error 的非独立测试命令二次分类。识别未完成的 cd 加 && 和对应 shell 语法诊断、有限的只读查询命令或组合中的查找失败、搜索无匹配或搜索错误。会记录原标签。允许的命令、退出码及输出匹配见源码。普通搜索返回 1 只在规则范围内视作无匹配，复合命令仍有误归因风险。没有普遍忽略非零结果，也没有新增测试通过信号。只改变决策输入，不修改模型看到的命令、观察或历史。

E 使用实验 004 同一 Go 可执行文件和独立 100 题画像。Low/Medium/High 先验分别是 63%、68%、73%，保持解题价值 $0.005、边际阈值 $0.0001 和 3 请求预测长度。复用范围和依赖见[原记录](../dynamic/README.md)。C 和 E 同时存在决策与输入两方面差异。历史 D 是解释策略差异的参考，本轮没有额外采样 D。

## 保持一致的执行条件

- [原 50 题](../cases.json)和[原镜像摘要](../pins.json)，SWE-bench Pro V2 非 Hard，不换题、不依据结果重抽。C、E 每对同机同镜像，独立会话、生成工作区、补丁与判分容器。
- GPT-6 Luna、mini-SWE-agent 2.4.6、P2 原模板。最大输出 16,384 Token，step_limit 0、cost_limit 3.0，单题 2,940 秒。生成容器断网，官方 `/tests/test.sh` 的时限 3,000 秒。每个生成和判分容器均为 1 CPU、4 GiB。
- 关闭自动改档、遮蔽和交接。每题每组缓存键独立且稳定，Low 基准和 `configuration_update` 重放沿用 004。两组没有主动共享缓存键。缓存实际计费以回执为准。
- [fleet.py](fleet.py) 对 004 worker 和调度器做最小替换，改组名与离线断言，转发器由调度器在在途请求结束后回收。正式网关、工具解析、原有费用公式和官方判分沿用原文件。五节点的正式队列以 QUEUES 为准，文件下标从 0 开始。
- 有用量回执的请求按 004 单价重算。每百万 Token 普通输入 $0.10、缓存读 $0.01、短写 $0.125、12h 长写 $0.25、输出 $0.50。读写包含在输入内，推理包含在输出内。统计不含机器、存储与网络，也不是供应商的最终账单。

## 离线检查

在 `research/pro-v2-luna` 目录执行。公开表检查使用标准库，直接核算每条和逐题费用，不请求模型。历史检查额外核对 C 的规则能否重现 004 Session 和 005 alias 的动作。历史回放不能代替策略独立生成。

```powershell
python -B -m unittest policy06.test_simple policy06.test_refine policy06.test_audit policy06.test_metrics policy06.test_deadline dynamic.test_evidence dynamic.test_dynamic dynamic.test_audit
python -B -m policy06.metrics
```

### 官方判分超时的口径

实验 006 共有 100 份独立提交、99 份正式判分。唯一例外为下标 20 的 C 组。官方脚本达到原定 3,000 秒上限，没有返回奖励。保留首判状态，不延长时限，不重跑。E 的同题为 6/7，官方未通过。

- [超时记录](timeout20.json)包含判分运行中和结束时的文件摘要、时限、容器记录及 6 个请求 ID。[deadline.py](deadline.py) 核对文件、时间和提交信息，按原计价函数复算全部 6 次请求。未给官方结果填入分数。仅在 RUN 为 `policy06` 时检查这份归档，其他批次仍要求全部判分齐全。
- [逐题表](pairs.csv)的 `solved` 表示在时限内确认通过。超时行标记为 `verdict=TIMEOUT`、`solved=0`，保留费用，`passed` 和 `verify_s` 留空。比较完整正式判分时，两组同时排除下标 20。
- [回归测试](test_deadline.py)检查公开表和凭据，只有原始快照在本地时才执行完整的私有账本核验。使用原机的本地快照与回放文件可以离线执行 `python -B -m policy06.audit --final`。公开 CSV 的检查不需要这些快照。

## 在空目录复现真实实验

使用 004 的 Linux 运行环境与构建产物。核验的 SHA-256 位于 [survey/plan.py](../survey/plan.py)。新运行须另取 RUN 名称，避免覆盖历史。网关从 deepswe 现有环境读取凭据。SSH 隧道命令在独立终端保持运行，停止时在本地 `local/<RUN>` 放置 `stop`。任何运行中的会话都不能直接重启网关。目录已开始生成时禁止重放已有模型请求。仅需补判时在原节点使用 worker04.py 的 verify-only 入口和既有补丁。

```powershell
python -B -m policy06.fleet prefetch
python -B -m policy06.fleet check-gateway 0
python -B -m policy06.fleet deploy
python -Bu -m policy06.fleet tunnel
```

第二终端启动网关并确认可用。start 会实际调用付费模型。

```powershell
python -B -m policy06.fleet gateway 0
python -B -m policy06.fleet link
python -B -m policy06.fleet start
python -B -m policy06.fleet snapshot
python -B -m policy06.audit
```

全部判完后再同步一次，执行 `python -B -m policy06.audit --replay --final`。脚本在原节点读取已完成的公开轨迹部分，重建每步决策，交叉核验官方测试计数、补丁摘要、逐请求回执、档位、缓存与计费，导出 pairs.csv 和 steps.csv。只计算模型用量一次。再执行 `python -B -m policy06.report`，根据这两份表和历史公开数据生成对照页、summary.csv 和 paired.csv。

本次 1 号机因下标 31 的镜像层下载较慢，运行了 `advance.py 1 31 35`。该脚本仅在前面各题均结束、本题未能取得镜像、下一对镜像可用且双方都未生成时工作。临时暂停新题进入，使用同一个调度器与已部署的两组 worker 先完成下标 35，再恢复下标 31。两题仍各自从 Low 开局，没有跨题学习状态。

另外两对尚未启动的 Ansible 题（下标 5、42）用 [rebalance.py](rebalance.py) 从 1 号调整至 0 号，保持与历史 D、Low、Medium 相同的系统版本行并分摊任务。下标 27 在 3 号机拉取镜像后仅剩 2.68 GB 可用空间，通过 [space.py](space.py) 确认双方均未开始生成后，将两组一起调整至同内核的 1 号机，释放原节点本次独占镜像。

4 号机预取下标 33 时磁盘余量降至约 744 MiB，释放了本轮刚预取、尚未使用的该题镜像，等下标 21 完成再按固定摘要拉取。为减轻该机后续压力，用 [finish_queue.py](finish_queue.py) 将未启动的下标 39 调回历史 D 和 alias 所在的 0 号机。下标 47 最初预留在 2 号机。因该机下标 20 的测试运行时间较长，下标 47 在拉取前释放排队位置，整对交给同内核的 1 号机。4 号机下标 33、40 允许两路判分，1 号机下标 47 保持串行。

2 号机在下标 20 仅剩 C 组判分时运行了 `advance.py 2 20 38 --one-verifier`。下标 38 的 C 组生成结束后等待被下标 20 占用的同组判分锁。直接用原 worker 在空闲槽执行 E38。待 E38 完成，[verify38.py](verify38.py) 核对 C38 的进程身份、锁、已提交补丁与未开始判分的状态，停止等待锁的进程，用原 worker 的 verify-only 入口对同一份补丁进行首次判分。原调度器因此记录一次等待进程退出。判分前后复核补丁、生成回执与轨迹摘要，全程没有重新采样。每个容器的 CPU、内存和官方脚本时限均未调整。新复现直接使用最终队列即可，无须调用这些临时调度脚本。

`python -B -m policy06.openings --remote --final` 从本次五台服务器复核实际首轮与执行参数。只输出摘要，不导出提示词、配置或密钥。生成 openings.csv 后可使用 `python -B -m policy06.openings --final` 离线验证。C、E 同题必须完全一致。与历史 D 的题面在仅归一化官方模板注入的内核版本行后必须一致，另列原文不完全相同的下标。

- `original_current` 复现该题 E 的此前状态，仅将当前批次替换为原始识别结果。与实际档位比较可看出某次修正是否立刻改变了选档。
- `original_effort` 从第一步起按旧 Session Policy 重算，固定实际轨迹上的观察和用量。可能包含此前不同选档的累积影响。
- 两种离线比较都没有生成替代补丁，不能据此估算替代轨迹的通过率或把相关费用宣称为节省。判断省钱要比较真实的分组账本。
