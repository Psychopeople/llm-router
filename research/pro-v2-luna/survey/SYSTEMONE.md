# Open-Jev 官方服务接口复核

[实测账本](steps.csv) · [逐请求对照](systemone.csv) · [旧 CodeWhale 协议](cw_native/contract_wire.md) · [复核命令](RUNBOOK.md)

## 要回答的问题

正式轨迹使用 [judge.py](judge.py) 的本地 `/decide`，保留了分类分数、逻辑 Token、实际处理 Token 和耗时。CodeWhale 的原版校验还要求请求含 `model`、`state`，回执含 `model`、`usage`。原服务的 1,528 个双问答案都有效，但这 1,528 份完整回执没有一份满足原协议。改用原生 HTTP 接口会不会导致换档？

## 保持相同输入和分类分数的结果

| 调用方 | 请求 | 答案变化 | 档位变化 | 最大选项概率绝对差 | 逻辑输入 Token |
|---|---:|---:|---:|---:|---:|
| Switchyard DirectClassifier | 636 | 0 | 0 | 5.91 × 10⁻⁸ | 500,871 |
| CodeWhale 双问 | 937 | 0 | 0 | 6.08 × 10⁻⁸ | 1,518,228 |
| CodeWhale 节费 | 591 | 0 | 0 | 6.41 × 10⁻⁸ | 933,154 |
| LiteLLM 复杂度 | 767 | 0 | 0 | 4.85 × 10⁻⁸ | 938,108 |
| 合计 | 2,931 | 0 | 0 | 6.41 × 10⁻⁸ | 3,890,361 |

CodeWhale 在新的接口下，1,528/1,528 对请求及完整回执通过原版 Rust 校验。所有组最大置信度绝对差为 1.282 × 10⁻⁷。保留这点数值误差，避免把浮点输出当成字节相同。格式修复沿用上一档，不在这里另造一次判别。

**结论**　相同状态、问题和分数走原服务时，历史选档可复现。原始消息换成上游的原生消息窗口或首条用户消息会引入另一项变化，分别见 [Switchyard 原生窗口](direct_contrast.csv) 和 [原生用户输入](native_inputs.csv)。本表不能用来预估这些输入会得到的成绩。

## 新增的可选接入点

[SystemOne](jev_systemone.py) 只连本机环回地址。跨服务器使用已有的 SSH 本机端口转发。模型请求、判分器和账本均保持冻结，只有显式使用这个客户端的代码才走新协议。下面的片段需已启动兼容服务并准备好原版二进制，调用会使用该服务。复核既有实验用下一节的离线命令。

~~~python
from survey.jev_systemone import SystemOne
from survey import cw_native, direct_input, jev_window

service = SystemOne(port=8765)  # 示例端口，默认请求模型名 open-jev
effort, receipt = service.codewhale_user(cw_native, latest_request, recent_context="", saving=True)
# tokenizer 必须来自相同的模型版本。绑定一次，后续沿用 choose。
choose = jev_window.bind(service.decide, tokenizer, limit=4096)
result = direct_input.direct(messages, choose)

from survey import lite_session_router as hooks

async def classify_turns(prefixes, session_id):
    async with service.litellm() as client:
        router = hooks.from_service("user_turn", client)
        for prepared_messages, kwargs in prefixes:
            yield await hooks.route(router, prepared_messages, kwargs, session_id)
~~~

- CodeWhale 由 [Rust 适配](cw_native/__init__.py) 构造状态、双问并解析实际回执。`codewhale_user` 直接传真实用户消息，包含换行或以 `Coding task: ` 开头的原文均由 Rust 处理。历史摘要才用 `service.codewhale(cw_native, summary, saving=True)`，它会按约定将任务与近况分开。二者每次分别触发一次请求，使用时选其一。双问的六种组合仍投影到同一 Luna 的三档。
- Switchyard 由原版 libsy 选择窗口。可选 [jev_window.bind](jev_window.py) 在 HTTP 之前调用固定版本的 Open-Jev `compile_request` 和 `fast_backend._encode`。它给候选加上实际聊天模板，任一候选超长就原样抛出异常，调用方需显式处理。没有再次裁剪、自动换档或自动重试。若服务端已经检查长度，可直接用 `service.switchyard`，减少客户端分词开销。正式实测仍用有界摘要。
- LiteLLM 在独立进程内使用 1.113.2 自带的 `HttpJevClassifierClient`、`AsyncHTTPHandler`。直接分类使用 `await client.classify(text)`，只接受 `jev_classifier`。上例将同一个客户端接到原生预路由钩子，另接受同一用户轮的续接及会话固定。重试由执行器处理，不交给钩子。传入独立会话 ID，kwargs 中排除 `model`、`messages`、档位与已有会话 ID。须在异步上下文内使用，详见 [LiteLLM](LITELLM.md)。
- `decide(state, questions)` 限定为 choice 类型。拒绝不完整的回执、错误的选项和非法用量。异常交给调用方处理，不会默默选定某一档。

## 不调用模型的复核方法

从 `research/pro-v2-luna` 执行。前两条只用仓库及 Python 标准库。后两条需原始实验目录、五台机器的只读 SSH、[离线 Rust 依赖](cw_native/upstream_tests.md)和 [versions.json](versions.json) 中的既有环境。用到独立网络命名空间和临时环回服务。

~~~powershell
python -B -m unittest survey.test_jev_systemone
python -I -B survey/verify_export.py
python -B -m survey.jev_systemone_replay --probe 4
python -B -m survey.jev_systemone_replay
~~~

1. [回放器](jev_systemone_replay.py) 逐文件校验部署的 Open-Jev `api.py`、`metrics.py`、`server.py`、`serving.py` 和包入口。临时进程只允许环回通信，创建原版 `make_server` 与 `Predictor`。四台求解工作机只读原始轨迹。
2. 按会话、请求 ID 和轨迹哈希取**当时**的消息前缀。仅在状态、问题、选项顺序都一致时允许 `BoundScorer` 单次交回已存 logits 与用量计数。其余处理经过原版服务，包括按冻结温度换算概率、格式化、模型名和用量生成。没有重新运行权重或调用求解 API。
3. 新服务用 `open-jev` 接收请求，回传底座标识 `Qwen/Qwen3.5-2B`。分类头不生成文本，服务的 `usage` 为逻辑输入及 0 输出。此数字来自已保存的判别记录，不能作为供应商费用或新增消耗累计。原始 `/decide` 回执没有被修改。
4. CodeWhale 客户端通过 HTTP 解码的对象与服务端对象逐字段核对。包含耗时等扩展字段的原回执先经过 [Rust 请求与回执校验](cw_native/contract_wire.rs)，再移除耗时等不稳定字段。全量结果另与正式账本独立比对。公开表只包含标识、摘要、档位、判别概率、计数和差异。完整状态与工具文本不写入表中。验证器将表与正式请求、原始轨迹摘要以及 [CodeWhale 旧协议复核](cw_native/contract_requests.csv) 逐条关联。
