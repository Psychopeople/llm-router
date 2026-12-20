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

## 换成原生输入以后，HTTP 还会不会改变档位

[逐请求证据](native_http.csv) 将两个问题分开。先把正式实验的摘要换成上游原生输入，用同一份本地权重重新计算分类分数，再用这份原生输入和新分数运行官方 HTTP 服务。表中第三列比较输入，第四列只比较协议。两次完整服务回放得到相同的导出文件。

| 路径 | HTTP 分类次数 | 换输入后与正式选档不同 | 保持原生输入，仅换协议后不同 |
|---|---:|---:|---:|
| Switchyard 原生窗口 | 134 | 49 | 0 |
| CodeWhale 双问开局 | 50 | 1 | 0 |
| CodeWhale 节费开局 | 50 | 25 | 0 |
| LiteLLM 用户轮开局 | 50 | 28 | 0 |
| 合计 | 284 | 103 | 0 |

- Switchyard 有 502 个窗口超过 4,096 Token，未进入本表。入表的 134 个中有 25 个原本无法通过旧接口的字符或字节限制。能复算的工具批次偏短，49/134 不能外推至所有请求。
- CodeWhale 两组复用同题的原生分类分数，各走一次完整的 Rust 客户端解析，100 次完整回执全部通过。50 条题面均触发上游的 4,000 字符限制。21 条层级建议被采纳，另 29 条分别默认 Strong 和 Fast。双问组 50 个 High，节费组 21 个 High、29 个 Low。没有一次由 75% 节费门槛拦截。
- LiteLLM 的 50 个开局都分成 COMPLEX，全部映射到 High。接入真实 HTTP 客户端与 `user_turn` 后，另有 717 个工具续接匹配原版结果，不再调用 HTTP。排除 1 次格式修复，767 次可比请求中，原生输入与正式摘要的选档差异是 371 次。表中只统计真正发起分类的 50 次。
- 合计对应 234 个独立模型输入、284 次 HTTP 调用。原生输入和摘要的对比不能说明换用哪一种能多解题。回放的逻辑 Token 不再累加到正式账单。

在 [运行手册](RUNBOOK.md) 的原生复算和会话验证完成后，执行 `python -B -m survey.native_http`。它只在拥有原始轨迹的工作机上展开前缀，禁止外网访问。服务只接受与本地推理的输入、问题和选项顺序完全一致的一次评分。HTTP 服务、预测器、LiteLLM 客户端和 Rust 解析器使用上游实现，打分器只交回对应归档的 logits。脱敏表中的 `formal`、`local`、`http` 分别为正式决策、离线原生输入的本地决策、原生服务的实际决定。`source_id` 标出两组复用的分数，`continuations` 仅计免于重复分类的工具请求。
