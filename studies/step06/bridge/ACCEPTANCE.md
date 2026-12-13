# Step06 外部路由离线验收

2026-12-13。本轮未发起真实付费模型请求。校验范围包括实际 mini-SWE-agent 客户端、独立网关、模拟上游、历史轨迹、已有 Docker 镜像及原来生成的 P2 补丁。运行方法见 [RUNBOOK](RUNBOOK.md)。

| 验收内容 | 证据与结果 |
| --- | --- |
| 全部 Step06 回归 | `python -B -m pytest -q -p no:cacheprovider studies/step06` 通过 153 项，其中 bridge 25 项，无跳过 |
| 旧实验复核 | 原 `studies.step06.wide.audit.audit` 在 `experiments/step06-wide-20261213T1143Z/snapshots` 复核 48 条完整轨迹、608 次请求，另有 67 条中断尝试单独对账 |
| 仅用请求前信息 | [replay.py](replay.py) 在上述 24 题 P2/P3 两组中按历史顺序读取，核对题面哈希、会话、请求号、用量费用及工具配对。共 156 次多工具回复、794 条工具返回，模拟选择 low 217 次、medium 207 次、high 184 次 |
| 固定档与策略一致性 | [check_worker.py](check_worker.py) 用真实 mini-SWE-agent 2.4.6、同一个 DefaultAgent、同一版 P2 模板跑完七种模式。每组 4 次模拟模型调用、480 Token，起始消息一致，无额外消融头和附加提示词 |
| 执行顺序 | 先执行同一回复的两条命令，接着两次格式错误，再提前提交。请求次序为 (1,1)、(2,1)、(2,2)、(2,3)。检查官方纠错消息、工具 ID、上一轮进度、剩余预算、每次计费和提交之后未继续执行 |
| 实际发包 | [check_gateway.py](check_gateway.py) 在私有副本应用原生 progress.patch，重跑 native.check_sync。验证固定 Low、Medium、High，auto-progress 原生路径，跨档历史重放及关闭 configuration_update。失败请求未提交会话状态，incomplete 保留进度关联和此前已提交的档位 |
| 真实客户端联调 | [check_link.py](check_link.py) 跨主机通过回环转发连接真实客户端、真实网关与 MockTransport。两组推荐均为 low、medium、high。纯外部组发出 low、medium、high，示例约束组发出 low、low、low。两组均为 completed、incomplete、completed，均记 360 Token。每次模拟读取 40、写入 50。第二次在纯外部组尝试切档但未提交，第三次的 previous_effort 仍为 low |
| 工具环境与监控隔离 | 历史原始输出识别到 29 次 rg 缺失、16 次 pytest 命令或模块缺失、12 次 SymPy 原生摘要、1 次 probe 导入干扰。使用 llm-router-1 上 #13135 的已缓存官方镜像，断网、无额外插件，重放原始测试命令通过 34 项 |
| 官方判分及整题反馈 | 用新 prepare 入口固定 #13135 环境，隔离复制上轮 P2 已保存补丁及轨迹，以旧 attempts 作为历史请求记录，调用 `run.grade_episode` 和 SWE-bench 5.0.2。FAIL_TO_PASS 1/1，PASS_TO_PASS 33/33。整题回调一次，写出一条完成确认。另用单测核验判分异常、无正式报告、重复提交及回调中断 |
| 远程与分组隔离 | [test_http.py](test_http.py) 用本机 HTTP 服务核验 stage、decide、apply 和两类反馈，检查幂等键与推荐和执行档位差异。[test_session.py](test_session.py) 覆盖冻结、独立组、重复结算、同一反馈去重与未确认事件 |
| 配对汇总 | [test_report.py](test_report.py) 用合成判分文件验证同题胜负及成本计算，拒绝环境不一致和缺失记录。正式的非空补丁要求核对官方报告、补丁、判分脚本及输出摘要 |

## 验收边界

- 旧轨迹由之前的策略产生，模拟路由输出仅用于验证接口。没有为新策略跑 24 题真实对照，未测新策略通过率或成本收益。
- 实际发送到模拟上游的请求体可核验，供应商内部执行、真实缓存命中及实时计费未验证。模拟 Token 和费用仅用于核对记账逻辑。
- 正式判分使用一份已存在的补丁，验证了判分与回调的连接。未训练或调用 System1Router、Jev 等真实决策模型。学习服务需要自行持久化组状态和幂等键。
- 新入口与旧入口分开，复现实验仍使用原有脚本。监控改为读原始工具输出，基础模型没有收到测试摘要或路由提示。
