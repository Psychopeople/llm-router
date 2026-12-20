# CodeWhale 双问接口核验

**本地 Open-Jev 的答案可用于 CodeWhale 的选项校验。直接把本地返回的 JSON 交给官方 System One 客户端，1,528 次都会被拒绝。** 正式实验通过适配器调用策略函数。下表统计接口校验情况，与修题通过率无关。

2026-12-20 在本机离线核验 `local/survey05n/{0,1,2,4}.json.gz` 中 50 对同题轨迹。正式判别数共 1,528，另有 13 次格式重试沿用原档位，未触发新判别。

| 核验项 | dual | saving | 合计 |
| --- | ---: | ---: | ---: |
| 正式判别 | 937 | 591 | 1,528 |
| 另计的格式重试 | 1 | 12 | 13 |
| 恢复的开局原版请求体满足上游要求 | 50/50 | 50/50 | 100/100 |
| 开局实际本地请求结构满足上游要求 | 0/50 | 0/50 | 0/100 |
| 本地返回的 `answers` 两个选项均通过 | 937/937 | 591/591 | 1,528/1,528 |
| Python 交给 Rust 的两个选项均通过 | 937/937 | 591/591 | 1,528/1,528 |
| 本地返回的完整 JSON 通过上游回执校验 | 0/937 | 0/591 | 0/1,528 |
| Python 交给 Rust 的 JSON 通过上游回执校验 | 0/937 | 0/591 | 0/1,528 |

## 接口差异

1. [实验中的原版双问请求体](main.rs) 由 [decision_request_body](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1618-L1669) 生成，含 `model`、`state`、`questions`。100 个开局均通过 [valid_decision_request](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L413-L450)，序列化长度也未超过上游限制。这里的 `Open-Jev-2B` 是实验请求中写明的标签，不能据此填充响应中的模型名。
2. [routing.consult](../routing.py) 发送给本地 `/decide` 的字段是 `id`、`arm`、`text`、`questions`。原状态放在 `text`，缺少上游的同名 `state` 和 `model`。本次在发出前截获重建的请求，未连接服务。
3. [judge.py](../judge.py) 的返回值有 `answers`、`scores`、`logits` 与本地统计等，两层返回值都没有 `model` 和 `usage`。[valid_decision_response](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L452-L522) 要求有效模型名和[完整输入、输出 Token 计数](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L230-L249)。`processed` 和 `logical` 都是本地输入统计，无法据此确定供应商记账的输入、输出 Token。未补模型名、计数、费用或身份字段。费用本身不属于该校验的必需项。
4. 上游 [system_one_decide](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L388-L405) 会写入完整回执的校验结果。[正式适配](main.rs) 直接解码答案并调用 [decision_attempt_from_response](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1953-L2005)。因此，本次把 [validated_choice](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1819-L1861) 对每个答案单独运行，避免完整校验在缺少模型名时提前返回，掩盖答案自身的问题。

## 一处会影响记录精度的差异

[适配器](../routing.py) 采用 `format_response` 的选项、置信度和弃权标志，概率分布取自 `scores`。与 `answers.*.probabilities` 相比，dual 的 894 次和 saving 的 566 次至少有一个浮点值不同。转换成上游整数基点后，只有 dual 的题目索引 41 第 2 步发生变化。其 `thinking.off` 从 0.7169500046741217 对应的 7,170 变成 0.716949999332428 对应的 7,169。

两种表示下，全部选项、置信度基点、弃权标志及 `tier` 概率基点相同。该步的 `tier` 置信度为 4,969，低于 5,000 的门槛，思考建议未被采纳。此差异不改变选档。没有把两种表示当作逐字节相同的输出。

## 复现与边界

从 `research/pro-v2-luna` 使用 [Rust 离线测试的本地依赖](upstream_tests.md) 及已有任务归档、正式缓存和 `decision-check.json` 执行。输出仅含计数、版本、问题摘要与基点差异。

```bash
python -B -m survey.cw_native.contract_wire --scratch local/survey05/cw-native
```

[核验工具](contract_wire.py) 检查节点和适配器代码摘要、题号、会话、请求 ID、原日志与[既有证明](../decision_check.py)中的输入及校准摘要。只读取任务归档中的公开 `instruction.md`。用原摘要函数从题面恢复开局，再核对原摘要和 Rust 状态的两层哈希。100 个开局均匹配。所有 1,528 个记录的 `question_hash` 均匹配同一版原始双问，摘要为 `619cc38ac869a7ef3233cef6c4d8ccdeafc42409dca2494574c5687f44148877`。

[临时 Rust 入口](contract_wire.rs) 复用冻结的 21 段代码和正式 `route()`，从原归档提取未改写的请求及回执校验函数。100 个开局使用完整重建请求。其余 1,428 条仅保留了工具结果哈希，无法恢复原请求正文，回执核验只传入已核对的 `questions`。这是上游回执校验读取请求的唯一字段。缓存保留解析后的 JSON 对象，无法证明原始 HTTP 字节、网络重试或供应商结算。工具不重跑模型、选档或判分，也不改写任何缓存。
