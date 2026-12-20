# CodeWhale 双问接口核验

**本地 Open-Jev 的答案可用于 CodeWhale 的选项校验。直接把本地返回的 JSON 交给官方 System One 客户端，1,528 次都会被拒绝。** 正式实验通过适配器调用策略函数。下表统计接口校验情况，与修题通过率无关。

2026-12-20 将 `local/survey05n/{0,1,2,4}.json.gz` 与四台原执行机的 50 对同题轨迹逐一核对。在本机临时编译 Rust 并离线验证。正式判别数共 1,528，另有 13 次格式重试沿用原档位，未触发新判别。可下载[逐请求验证表](contract_requests.csv)。

| 核验项 | dual | saving | 合计 |
| --- | ---: | ---: | ---: |
| 正式判别 | 937 | 591 | 1,528 |
| 另计的格式重试 | 1 | 12 | 13 |
| 开局的原版请求体满足上游要求 | 50/50 | 50/50 | 100/100 |
| 工具调用后的原版请求体满足上游要求 | 887/887 | 541/541 | 1,428/1,428 |
| 多工具批次 | 195 | 68 | 263 |
| 工具调用数 | 1,201 | 652 | 1,853 |
| 实际本地请求结构满足上游要求 | 0/937 | 0/591 | 0/1,528 |
| 本地返回的 `answers` 两个选项均通过 | 937/937 | 591/591 | 1,528/1,528 |
| Python 交给 Rust 的两个选项均通过 | 937/937 | 591/591 | 1,528/1,528 |
| 本地返回的完整 JSON 通过上游回执校验 | 0/937 | 0/591 | 0/1,528 |
| Python 交给 Rust 的 JSON 通过上游回执校验 | 0/937 | 0/591 | 0/1,528 |

后续用 [Open-Jev 原版服务](../SYSTEMONE.md)对同一组分数进行隔离回放。新增接口得到的 1,528 份完整回执均通过上述校验，原始记录保持不变。

## 接口差异

1. [实验中的原版双问请求体](main.rs) 由 [decision_request_body](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1618-L1669) 生成，含 `model`、`state`、`questions`。1,528 个请求均通过 [valid_decision_request](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L413-L450)，重建 JSON 长 1,788 至 2,448 字节，均未超过上游限制。这里的 `Open-Jev-2B` 是实验请求中写明的标签，不能据此填充响应中的模型名。
2. [routing.consult](../routing.py) 发送给本地 `/decide` 的字段是 `id`、`arm`、`text`、`questions`。原状态放在 `text`，缺少上游的同名 `state` 和 `model`。本次在发出前截获重建的请求，未连接服务。
3. [judge.py](../judge.py) 的返回值有 `answers`、`scores`、`logits` 与本地统计等，两层返回值都没有 `model` 和 `usage`。[valid_decision_response](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L452-L522) 要求有效模型名和[完整输入、输出 Token 计数](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L230-L249)。`processed` 和 `logical` 都是本地输入统计，无法据此确定供应商记账的输入、输出 Token。未补模型名、计数、费用或身份字段。费用本身不属于该校验的必需项。
4. 上游 [system_one_decide](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L388-L405) 会写入完整回执的校验结果。[正式适配](main.rs) 直接解码答案并调用 [decision_attempt_from_response](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1953-L2005)。因此，本次把 [validated_choice](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1819-L1861) 对每个答案单独运行，避免完整校验在缺少模型名时提前返回，掩盖答案自身的问题。

## 一处会影响记录精度的差异

[适配器](../routing.py) 采用 `format_response` 的选项、置信度和弃权标志，概率分布取自 `scores`。与 `answers.*.probabilities` 相比，dual 的 894 次和 saving 的 566 次至少有一个浮点值不同。转换成上游整数基点后，只有 dual 的题目索引 41 第 2 步发生变化。其 `thinking.off` 从 0.7169500046741217 对应的 7,170 变成 0.716949999332428 对应的 7,169。

两种表示下，全部选项、置信度基点、弃权标志及 `tier` 概率基点相同。该步的 `tier` 置信度为 4,969，低于 5,000 的门槛，思考建议未被采纳。此差异不改变选档。没有把两种表示当作逐字节相同的输出。

## 如何从完整轨迹复现

从 `research/pro-v2-luna` 运行。第一条命令只在本机核对已发布 CSV、摘要和正式缓存。第二条命令使用已有 SSH 配置，对 0、1、2、4 号原执行机作只读复核，要求 [Rust 离线测试的本地依赖](upstream_tests.md)、锁定归档、正式缓存和 `decision-check.json` 均已存在。

```bash
python -B -m survey.cw_native.contract_requests
python -B -m survey.cw_native.contract_requests --fetch
```

- [请求核验](contract_requests.py) 按节点、题号、会话、请求 ID、尝试编号和前次用量匹配正式记录，并核验[已有证明](../decision_check.py)中的输入及校准摘要。
- [只读采集](contract_worker.py) 先验证源码、Rust 二进制、整份 `traj.json` 和 `choices.jsonl` 解析内容的摘要。再按消息中的请求 ID 定位，把当前响应之前的完整前缀传给原来的 `batch` 和 `summary`。逐条比对工具调用 ID、命令摘要、输出摘要、返回码，以及原始判别输入和摘要哈希。13 次格式重试核实沿用上一档，未生成双问请求。
- 唯一例外为 saving 第 33 题（从 0 起算的索引 32） 第 3 次求解请求，HTTP 500 后无助手回包。选择记录、判别 ID、尝试记录和最后一条工具结果完整，故用退出消息之前的前缀核验。表内标记 `exit_http500`，主模型的用量和费用保留缺失。
- 每份原始双问均由执行机上的冻结 Rust 和[本机临时编译的 Rust](contract_wire.rs) 独立构造。两端的 JSON 对象逐条匹配。`state_hash` 和 `question_hash` 也与全部 1,528 份判别回复一致。统一问题摘要为 `619cc38ac869a7ef3233cef6c4d8ccdeafc42409dca2494574c5687f44148877`。还按原始 Python 调用顺序重建了 `/decide` 的请求，在发送前截获，未调用模型或本地服务。

[逐请求表](contract_requests.csv) 只含已有请求 ID、哈希、数量及状态。哈希 `native_sha256`、`local_sha256` 对应各自 JSON 对象的排序键紧凑编码，空格和键顺序不参与比较。问题顺序另由原有的 `question_hash` 校验。`native_bytes` 是重建的原版请求 JSON 的 UTF-8 字节数。正文只通过 SSH 传到本机内存。此核验没有捕获原始 HTTP 字节，也不能验证真实传输重试或供应商结算。CSV 按 LF 保存的 SHA-256 为 `e90cb5c9fecade0bd429eb3f424cddf6e48e1dc48cad98ac54294948263f0771`。

## 不访问执行机的简化复核

```bash
python -B -m survey.cw_native.contract_wire --scratch local/survey05/cw-native
```

[本地复核](contract_wire.py) 从已有任务归档的公开 `instruction.md` 恢复 100 个开局。其余 1,428 条在本机只有工具证据摘要，故此命令只使用已有问题定义核验后续回执。完整的 1,528 份请求正文需要使用上面的 `--fetch`。两种模式均不重跑选档、模型推理和判分。

## 供其他离线检查复用

在 `contract_wire.validator(...)` 的上下文中，`contract_requests.capture(cache, call)` 返回按请求 ID 索引的内存对象。每项的 `native` 是原版请求体，`local` 是本地请求体。要保持实测问题选项顺序，请用 `local["questions"]`，输入状态取 `local["text"]`。切勿打印或保存正文。对单独取得的新响应可以运行以下接口。

```python
checks = call({"mode": "protocol"}, [{"request": native_body, "response": new_reply}])
request_valid = checks[0]["request_valid"]
response_valid = request_valid and checks[0]["response"]["full"]
```

调用方必须明确区分新生成的回复和历史记录。该接口不补填任何模型、身份或用量字段。
