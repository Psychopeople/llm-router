# 复用上游可执行程序的离线对照

## 要验证的问题

正式适配继续使用实验开始时冻结的版本。MoM、gh-aw 路由表、Switchyard 和 CodeWhale 通过本机可执行文件接入。有的选择只需计算一条分数，但每次启动程序又要载入模型清单、运行时或配方。如果复用进程，选档是否变化，节约了多少本机时间？

[可选传输层](native_stream.py) 使用已有可执行程序的 JSON 行协议。每个工作进程最多保留五个子进程。Switchyard 的阶段路由、直接分类分两条管道。直接分类先读取官方问题，收到回调选择后再交还给原版 Rust 校验。CodeWhale 的请求构造和回答解析、vLLM Go 配方、gh-aw Go 排名不改动。控制机另用一个 Node 进程运行原版 gh-aw JS。每次仍按给定历史重建路由状态，用户消息、问题选项和判定结果都没有跨会话复用。

### 使用边界

仅在按 [RUNBOOK](RUNBOOK.md) 部署的独立、串行、单用途实验进程中选择此模式。上下文会临时替换适配器模块内的标准输入输出调用。它不修改用户目录的上游文件、全局 subprocess 或执行器。退出时关闭进程、清理进程内的投影缓存和两问模板缓存。禁止嵌套安装、跨线程或活动服务热切换。若需并发，每个独立路由工作进程各建一个上下文。首个调用负责启动对应程序，超时、破损帧、回调异常会关闭通道，拒绝自动重发。CodeWhale 的 parse 操作如果正常拒绝未知候选，仍由上层按原设置回退，管道可以继续处理下一条输入。部署摘要不匹配直接报错。

```python
# 在与本轮相同的 Linux 部署目录下，传入已冻结版本清单中的 files 字典。
# 此处仅展示调用边界。正式验证用下方隔离回放命令，已禁止网络连接。
from native_stream import installed, begin_episode
import routing

with installed(routing, pins):
    begin_episode(routing)
    router = routing.Survey("stage")
    try:
        first = router.decide(visible_messages, {}, request_id)
    finally:
        router.close()
```

每题先调用 begin_episode，再创建自己的 Survey 实例。控制机用 `installed(gh_native, pins, history=True)`，再调用其 `adaptive(history)`。当前测得的结果只适用于离线传输。此入口未作为新一轮真实实验的默认配置。

### 怎么测试

[回放脚本](stream_replay.py) 在每台结束实验的原机器上启动两个全新的 Python 进程。0、2 号先跑原入口，1、4 号先跑复用入口。单次离线回放限 900 秒，超时终止该回放进程组，拒收部分结果。两个进程都禁止 Python 对外连接，保留编译好的同一份 Go 和 Rust 程序。每种入口都调用同一个 [replay.py](replay.py)，逐条检查除计时外的所有决策字段，并绑定先前核对过的轨迹、尝试、决策摘要和完整请求列表。每题每组的第一次决策前都清空 Go 投影和 Rust 问题模板的 Python 缓存，避免一个组为另一个组预热。两种入口都保留题内缓存。时间不包括清空缓存及安装操作。原始判别器分数及清单分类已解析标签取自实际记录。反馈仅在内存里重放。

在 `research/pro-v2-luna` 运行下面的命令。数据源为独立审核保存的原始轨迹、已完成的标准回放与历史记录，不调用主模型，不启动评测容器。

```powershell
python -B -m unittest survey.test_native_stream
python -B -m survey.stream_replay 0 1 2 4 workflow
```

| 输出 | 如何解释 |
| --- | --- |
| [streams.csv](streams.csv) | n 为参与本机比较的路由决策次数，invoked 为真正进入复用管道的决策数，frames 为收发的 JSON 对数。faster 是复用入口耗时较低的次数。 |
| [steps.csv](steps.csv) | replay_fresh_ns、replay_reused_ns 从 Survey.decide 入口到返回，单位为纳秒，含取证、构造和解析。replay_frames 为本次 JSON 对数。整题保持、格式重试仍做一致性核验，但不进入耗时分位数。 |
| [workflow.csv](workflow.csv) | 历史自适应另在控制机对每个历史前缀运行原版 JS。每个入口测三次取中位数，含原版反馈重建。首次调用仍会启动进程。这里不使用执行器读档耗时。 |

LiteLLM 两组原本就在进程内分类，或复用同一会话的 Session Policy 进程，两次保持原入口。比较体现主机负载和重复测量的自然波动。任务分流可以命中原来的投影缓存，多数步骤不会启动新进程。清单标签仅保存了解析结果和原答复哈希，无法重建原始生成文本。

这些数值不含 Jev 或 Vela 神经网络前向、清单分类 API、容器运行、判分、控制机等待、进程外网络或付费模型延迟。常驻模式安装时还要一次性检查版本摘要，这部分发生在请求之前。CPU 负载、文件缓存、请求顺序和首次初始化会影响耗时。不能把离线分位数差额当成真实整题加速或 API 成本节省。

### vLLM 任务分流为什么需要分开看

[正式适配](native_adapters.py) 缓存 Go 投影的完整结果，包含任务通道。每个执行进程只负责一组中的一道题，首轮 Vela 信号固定。除了首轮信号，输入还包含是否已进入工具循环和上一主请求是否达到 200,000 Token。同题相同输入直接复用。工具输出发生变化不一定触发 Go 进程。

[逐请求表](steps.csv) 的 `task_lookup` 将本题中首次遇到的输入标为 `first`，重复的标为 `repeat`。先按同题历史重建，再逐条与常驻程序实际收取的输入数核对。两类耗时取自正式记录，均包含特征构造。此处没有单独测 Go 函数的净耗时。格式重试不参与，主模型的提示词缓存另行计量。

### Switchyard 会话内增量发送

另有一组对照，只对 Stage 生效。两边都复用进程，基线每次重建状态，对照端持续使用当题的原版 StageRouter。这样可以把减少进程启动次数与减少重复计算分开看。按 [构建与调用说明](stage_native/README.md) 准备独立二进制文件 `local/survey05n/stage_session`，再运行 `python -B -m survey.stage_session_replay`。带节点号只做单机诊断，四台完整回放才写汇总凭据。命令不写回线上路由状态。

[逐请求表](stage_session.csv) 的 full、delta 分别表示全量和增量传输。`*_drives` 是本次调用上游驱动的次数，按完整工具批次及开局计。`*_bytes` 统计发往本地 Rust 的 JSON 长度，不含换行和响应。`*_ns` 计入 Python 可见消息投影、协议编码、进程通信及原版执行，单位为纳秒。只在工具批次上计算两侧 P50。格式重试不进入驱动，前缀长度随修正消息增长。已归档的选择、来源和诊断均须相同。

Python 仍检查完整可见前缀是否被修改，Rust 仍对累计上下文构造请求。这种做法节约转发和重复判定的时间，不减少模型收到的内容。
