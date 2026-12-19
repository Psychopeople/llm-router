# vLLM Semantic Router 源码对照

[构建程序](build_mom.py) 固定在 [85ec9a31](https://github.com/vllm-project/semantic-router/tree/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3)。正式路径复用 [Balance 配方](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/config/recipes/built-in/latest/mom-v1/recipe.dsl)、原始 DSL 编译器、加权投影、分段和 Go 决策引擎。输入取自 [实验 003](../vsr/README.md) 保存的首轮 Vela 结果，按可见首条用户消息的完整 SHA-256 精确匹配。每次后续调用只更新工具循环标志和上一请求的输入长度。迁移后的第 40 题有一个此前未见的首轮消息，另用相同权重和问题补算一次。其余命中直接使用历史记录。未运行完整的 vLLM 推理服务。

[正式适配器](mom_main.go) 把六种答案转换成规则引用。为了检查这里写入的阈值和标签，[独立构建](vllm_check.py) 删除了这段转换，直接编译上游的 [applySystemOneAnswer 及其辅助函数](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/classification/classifier_signal_systemone.go#L1070)、同包的数值谓词，以及完整的 modelservice.Answer 类型。两条路径共用相同的 DSL 和决策引擎。独立二进制支持输入图像、明确纠错、禁用工具等额外条件，仅供离线复查。

## 本机复查

准备好原始归档和构建出的 `mom-native` 后，从 `research/pro-v2-luna` 执行 `python -B -m survey.vllm_check`。首次构建可能需要按上游 go.sum 下载依赖。两条决策路径都通过本地标准输入输出交互。

| 检查 | 2026-12-20 实际结果 |
| --- | --- |
| 63 种历史首条消息和 1 种迁移后新增的首条消息，分别设为开局、工具循环和 200,000 Token 长上下文 | 192/192 个分数、分段与优先通道完全相同。64 个首轮全部选中 agentic |
| 阈值附近的合成输入，包括工具、事实、纠错、难度和投影分界 | 24/24 组输出一致 |
| 独立二进制的优先级与工具开关分支 | 16/16 个预期通道匹配，覆盖配方 10 条路径 |

**应当怎样解读。** 63 种历史首条消息来自 50 道题的多组去重输入，新增的 1 种来自同一题的[环境版本差异](INCIDENT.md)。总计仍为 50 道独立题目。实验只取分数的组按投影决定档位。按任务选择的组把 agentic 映射成 High，一进入工具循环就会优先命中这个通道，长上下文也映射到 High。即使路由器支持许多通道，在这批题上也可能一直用 High。请看实际档位计数再解释对照效果。

**仍有限制。** 保存的任务类别没有全量选项概率，因此只检验此配方使用的已选类别，该规则没有概率门槛。needs 只保存路由所需的三项概率。合成样例直接传入对话和图片标记，无法验证上游端到端检测器。生产多模型服务中的模型分配、缓存、负载均衡与重新推理耗时均未测试。
