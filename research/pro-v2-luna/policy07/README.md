# 实验 007 · 编程 Agent 的双向 Session Policy

[回放记录](EXPERIMENT.md) · [逐决策数据](actions.csv) · [上一轮 E](../policy06/README.md)

新策略名为 `bidir`，配对对照名为 `E`。仅显式选用新策略才会改变选档。C、D、E 的既有代码、会话和结果保持原样。这里沿用 GPT-6 Luna 单模型三档、P2、mini-SWE-agent 2.4.6、官方测试脚本和上一轮计价，不增加模型调用。没有接入 Jev 或替换成本模型。

## 1. 改动边界

- [构建器](build.py) 在独立临时目录调用 [004 构建器](../dynamic/build.py)。上游锁定到 [vLLM Semantic Router 85ec9a31](https://github.com/vllm-project/semantic-router/tree/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg)，先校验源文件的组合摘要，再逐一核对编译使用的 8 个 sessionpolicy 文件。运行时不需要 vLLM 服务。
- 只在临时的 004 驱动副本插入证据字段、逐题状态及 `bidir` 分支。沿用原版 `Memory.Served/Observe/Decide/Begin`、工具测试摘要解析、相邻档移动和 E 的错误分类。对照组仍使用原来的 session 分支。与 E 相同，任务价值 $0.005，效用门槛 $0.0001，预测长度 3，单次费用使用独立画像均值，Low / Medium / High 成功率先验为 63% / 68% / 73%。
- [Go 保护逻辑](release.go) 每批给上游提供保持和存在的相邻候选。原版在连续任务里有 [down_needs_a_reason 限制](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/sessionpolicy/policy.go#L405-L418)。不伪造新任务或提速要求。只有原版选择保持、该限制确实拦住低档、低档效用至少高出 100 微美元且具有新证据，才放行一次相邻降档。保留原版升档与无法归因时保持的逻辑。
- 保护逻辑在 Go 进程内更新实际持有的档位。每题一个进程。开局 Low，格式重试复用上档，不消费上一批工具结果。每批至多移动一级。已降档后出现新的失败仍能立即升档。

## 2. 降档证据

[证据提取](evidence.py) 只读取当前请求前可见的最后一批工具结果，使用调用 ID 关联命令，不执行命令，不用隐藏输出、标准补丁或最终判分。

| 信号 | 何时获得降档资格 | 防误判措施 |
|---|---|---|
| `passed_test` | 当前批次有可归因的独立测试，退出码为 0，原版解析出通过 | 非零、矛盾、收集错误和可识别的失败会阻止降档。已识别的失败按规范化命令跟踪，必须由对应命令在干净批次重新通过。无关通过无效 |
| `distinct_reads` | 连续两个合格批次都有此前未见的读取命令与新输出 | 同一回复多工具只计一个批次。重复探查打断连续计数。只认可有限的只读命令。流程进展是推断，不能证明任务已完成 |
| `checked_patch` | 同一条仅含 Git 检查与查看的 `&&` 链里，独立的 `git diff --check` 成功，独立的 `git diff --stat` 有非空变更统计 | 允许将单独展示的 diff 接到 head。检查本身接管道、夹杂测试、写入或不明命令均不放行。只表示补丁经过基础检查，不表示测试通过 |

同一批有写入、工具缺失、未归因调用、截断、退出码冲突等情况时，整批不能产生降档资格。对于以分号分隔的受限只读组合，只把最后可确认的非空 Git 展示作为一次弱观察（`patch_read`），不从前面的退出码推断通过。已知测试失败优先于任何补丁或只读信号。未识别的复杂测试不会自动成为通过证据。

当前保护偏保守。测试命令的目录、参数或包装方式改变，可能无法解除之前的失败。相同测试命令重复通过不会再次单独触发降档，除非中间观察到该命令失败。没有额外访问工作区来识别等价命令或确认补丁正确性。

## 3. 接入

在 `research/pro-v2-luna` 运行，使用 Python 3.10+、Go 1.23+ 和项目内已校验的上游归档及 004 画像。当前机器使用 Go 1.27.5。构建产物只写到 `local/policy07/`。组装五台节点包还需保留 `local/dynamic04/` 原始二进制和画像用于核对。

```powershell
python -B -m policy07.build
python -B -m policy07.bundle
```

[Python 入口](decision.py) 与原 worker 的调用方式一致。每题创建一次。传给 `decide` 的是当时的完整官方消息和上次模型请求回执，开局回执为空。

```python
from pathlib import Path
from policy07.decision import Decisions

router = Decisions("bidir", Path("local/policy07"))
try:
    opening = router.decide([{"role": "user", "content": "offline"}], {})
    assert opening["effort"] == "low"
finally:
    router.close()
```

[执行包](bundle.py) 为每台机器产生 `worker-0.tgz` 至 `worker-4.tgz`，复用 006 的题单分配、执行器和判分流程。在 Pro V2 原运行目录下新建独立运行子目录，按节点解包。工作进程支持 `worker04.py smoke E` 和 `worker04.py smoke bidir`。将各自标准输出存入 `smoke-E.log`、`smoke-bidir.log` 后，原调度入口 `run04.py <节点编号>` 可识别两组。正式运行仍需要单独的网关、转发通道与预算，会产生费用。不要把包解到旧运行目录。006 的归档核对器只接受原组名，不能直接用来汇总 007 的未来实测。

`choices.jsonl` 中的 `utility.chosen` 是官方原始选择，`guard.applied` 是包括保护后的动作，`effort` 是交给网关的档位。实际发送档位以网关 `wire_effort` 为准。工具决策另记 `guard.signal`、`reason`、`pending_tests`、`read_batches`、`down_gain_micro_usd` 和 `margin_micro_usd`。开局和格式重试没有新的效用或保护决策。

## 4. 离线检查

```powershell
python -B -m unittest policy07.test_evidence policy07.test_decision policy07.test_bundle policy07.test_offline
python -B -m policy07.offline
python -I -B survey/vllm_session_tests.py
```

`policy07.offline` 无参数时汇总已提交的表。`--cached` 用本机脱敏回放记录重新关联历史请求。`--fetch` 通过 SSH 在五台原节点的独立临时目录中做执行器模拟、网关模拟及逐条历史回放。`--gateway` 只在 0 号机运行模拟执行器与网关。远端使用已有实验环境和轨迹，模拟使用替代模型回复与 MockTransport，不启动真实模型或官方判分。新结果位于 `local/policy07/actions.csv`，不会覆盖已提交的表。
