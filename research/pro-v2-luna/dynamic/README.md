# 实验 004 · Pro V2 真实动态路由

[正式结果](EXPERIMENT.md) · [逐题](pairs.csv) · [逐请求](steps.csv) · [实验 003 的离线对照](../vsr/README.md)

## 研究边界

本次只改变 GPT-6 Luna 的 reasoning effort，不引入其他候选、反馈训练、用户模拟对话或额外模型。两组共用冻结的 Pro V2 题面、镜像、官方执行器与判分。每一题单独启动 Go 进程，开局 Low。所有换档都发生在工具批次返回后、下一次请求发出前。官方提交结束后没有额外的总结请求。

上游为 [vllm-project/semantic-router 的 85ec9a31](https://github.com/vllm-project/semantic-router/tree/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg)。这里复用 Go 实现，执行入口为 Pro V2 的 mini-SWE-agent。没有运行完整的 Envoy、在线分类器或用户反馈服务。

原 Pro V2 运行参数保持不变。mini.yaml 中 step_limit 为 0、cost_limit 为 3.0，worker 设置每题 2940 秒，单请求最多输出 16,384 Token。每个生成或判分容器使用 1 CPU 和 4 GiB 内存，网络关闭。官方判分脚本超时为 3000 秒。这套参数与早期 Step06 Verified 实验不同。

| 部分 | 复用范围 | 本轮适配 |
|---|---|---|
| 换档 | extproc 的 placeAt、ladderMove 及相关移动函数 | 用同一模型的三档替代候选身份和协议常量。相邻移动只走一级，不生成额外档位 |
| 工具反馈 | classification 中的 TestRunStatusOf，支持 pytest、unittest、Go、Jest、Vitest、Cargo | 按工具 ID 关联，校验可见输出、命令、返回码。按批提交，不伪造用户对话 |
| Effort Ladder | 上游档位移动逻辑 | 本地定义触发条件。可信测试失败立即升档。连续两批有错误或一批至少两个错误也升档。可信通过且该批没有可归因的错误时降档。真正换档后清零错误连续次数 |
| Session Policy | 原始 sessionpolicy 非测试源码及 Memory.Served、Observe、Decide、Begin | 每个工具批次构成一次新决策机会。用上次请求的实际用量、工具和测试结果进入原始效用计算。可选保持、升一档。可信通过后开放降一档并置 PaceFaster |
| 请求与计量 | [原工作进程](../worker.py)、官方模板、Step06 原生网关、bridge 的 wire_details | worker04 只在发送前设置档位。关闭自动改档、遮蔽和交接，记录实际发送参数与缓存键 |

## 证据与时机

- [evidence.py](evidence.py) 仅读取上一条 assistant 之后连续出现的 tool 观察，不按数组序号猜配对。提交中断后未执行的命令没有观察，不作为结果。看不到的截断内容也不参与判断。
- 单个可信测试要满足执行命令可识别、摘要符合上游格式、返回码方向吻合。受限的 cd、环境变量、timeout 包装可以识别。管道、复合 shell 或随意打印的通过摘要不确认测试成功。复杂命令非零仍可能成为普通错误。工具缺失、空搜索、无可靠退出码单列。
- [decision.py](decision.py) 发给 [Go 进程](router.go) 的内容仅有观察、已完成请求的用量与费用。路由结果和摘要不写进主模型消息。一次多工具回复最多移动一档，格式错误重试不复用证据。当前策略无法保证区分每个非零返回的根因。
- 官方用户对话策略的触发条件在单题任务里通常不会出现。这里明确替换了决策边界和反馈信号。只靠工具返回就能自动运行。一个工具测试通过仅表示当前测试结果，不能当作整题已解决。
- [build.py](build.py) 在构建时验证上游文件合并摘要，使用另一批 [100 道画像题](../../routefm-150/original/episodes.csv) 的三档汇总。固定中等复杂度。Low、Medium、High 的画像通过率为 63%、68%、73%，每次请求的历史总成本均值约为 $0.000224、$0.000383、$0.000503。费用单位取一个历史平均请求，包含其输入、缓存和输出。原效用函数使用 3 次请求的预测长度。解题价值取 $0.005、换档收益门槛 $0.0001，均为本轮预设。该均值不预测某一次切换的实际缓存损失，画像数据与 Pro V2 也存在分布差异。
- 网关使用同一题同一策略的稳定会话键，保持 Low 基准并通过 configuration_update 重放已生效的档位变化。每次外发前检查模型、会话键、最后的有效档位。请求 ID 与内容指纹共同去重。断链重连只返回同一请求的响应，不通过重新生成来替换失败。

## 文件和复现

以下命令从 research/pro-v2-luna 执行。Windows 本地使用 Python 3.12 和 Go，服务器使用实验 002 已冻结的 Linux amd64 运行时。先将上述提交的仓库根目录以原始 LF 放到 local/vsr，或使用之前的同版本源码。借助 PATH 上的 Go 或 local/vsr/go/bin 中的编译器。

```powershell
python -B dynamic/build.py
python -B -m unittest dynamic.test_evidence dynamic.test_dynamic
```

[集群脚本](fleet.py) 面向前一轮的五台机器和 /root/workspace/pro-v2-luna50-r1。需要原始 worker_compare.py、mini.yaml、code、tasks、pins.json、cases.json 及两个既有虚拟环境。worker 与模板有 SHA-256 检查。每次新实验须使用全新的 RUN 目录，旧账本只读保留。网关使用 deepswe 原有服务端环境，密钥无需放在客户端或其他节点。

以下准备命令会部署文件、拉取镜像并跑模拟回执，不调用付费模型。模型网关仅绑定回环地址。实际实验中早期判分按主机串行，后续启用 parallel-verify 让每组有独立的判分槽。每个容器的脚本、CPU 和内存限制始终相同。

```powershell
python -B -m dynamic.fleet prefetch
python -B -m dynamic.fleet deploy
python -B -m dynamic.fleet check-gateway 0
python -B -m dynamic.fleet parallel-verify
```

正式运行会调用付费 API。在一个终端持续运行 tunnel，在第二个终端启动网关并检查 link，再启动两组队列。可先对单一节点执行 start 0，检查第一题后对其余节点执行 start 1 2 3 4。网关只启动一次。开始真实请求后不要通过重启网关恢复网络。

```powershell
python -Bu -m dynamic.fleet tunnel
```

```powershell
python -B -m dynamic.fleet gateway 0
python -B -m dynamic.fleet link
python -B -m dynamic.fleet start
python -B -m dynamic.fleet status
python -B -m dynamic.fleet snapshot
python -B -m dynamic.audit
```

[run04.py](run04.py) 按队列为每题拉取固定摘要，一题两组、各自独立生成。已判分自动跳过，已生成可单独恢复判分。出现部分已计费轨迹时会停止该节点等待检查。不可删除尝试记录盲目重跑。镜像管理仅释放本轮新拉且没有容器使用的准确引用。慢速镜像可按原仓库的公开分层摘要预取，镜像仍通过 Docker 原始摘要加载。

本轮因不同节点拉取大镜像的速度差异，将未开始的 34、32、38、20、39、47、25 号题成对调往 deepswe。[fleet.py](fleet.py) 中的 QUEUES 保存了最终分配。按顺序 deepswe 与 llm-router-1 至 4 分别承担 19、14、7、5、5 对。每道题的两组在同一台机器判分，最终审计逐题检查其位置。可通过环境变量 PRO_JUMP_1 和 PRO_JUMP_2 设置 SSH 跳板，本轮分别使用 llm-router-4 和 llm-router-3 传输部分镜像分片。

[snapshot.py](snapshot.py) 只读导出实验回执和判分摘要到 local/dynamic04。费用和判分核对需保留原 local/tasks.tgz、实验 001/002 的本地账本及当前编译产物。只在五个节点全部结束后运行正式审计和出表。

```powershell
python -B -m dynamic.fleet snapshot
python -B -m dynamic.fleet diagnose
python -B -m dynamic.audit --final
python -B -m unittest dynamic.test_evidence dynamic.test_dynamic dynamic.test_audit
python -B -m dynamic.results
```

检查完整快照后关闭专用网关和转发。在 local/dynamic04 下创建 stop 文件会让隧道监管进程退出。保留服务器和本地的原始实验记录。原始输出与日志不提交到 Git。

## 本轮中断与恢复

- 第 36 题两组首请求均收到网关 HTTP 504。没有模型返回值，也没有执行工具。先用 snapshot 对齐工作进程、网关和外发记录，确认两次均无用量回执。运行 `python -B -m dynamic.archive_opening 36` 只把原目录移动到服务端 interruptions 下。确认网关恢复后，使用 `python -B -m dynamic.fleet start 1` 从原始题面开始。两次超时保留在账本中，审计单独核对，未知的供应商扣费不填成零。
- 第 47 题在 deepswe 上同时判分时可用内存下降至约 200 MiB，两份官方测试进程均达到 3000 秒超时，未产生有效奖励。为此 [worker04.py](worker04.py) 对该题固定使用串行判分。保留原始超时日志和摘要，使用同一镜像、脚本、每个容器的资源限制和原始补丁。
- 对上述无判分结果的超时，在服务器 dynamic04 目录使用 `/root/swe-venv/bin/python -Bu resume_verifier.py 0 47`。该入口要求工作进程日志明确显示 tests/test.sh 超时，拒绝覆盖已有判分结果，禁止发起模型请求。判分后逐文件复核生成记录、工具轨迹、原始决策、尝试与补丁的 SHA-256。
