# 两组上游 Go 单测离线复核

在 `research/pro-v2-luna` 下运行 `python -I -B survey/go_upstream.py`。可加 `--only vsr`、`--only awf` 或 `--verbose`。需 Python 3.10+、Go 1.27 和下列本地材料。默认工具链位于 `local/vsr/go/bin`，也可用 `--go` 指定可执行文件。

| 冻结源码和本地输入 | 顶层测试 | 子测试 | 主要覆盖 |
| --- | ---: | ---: | --- |
| [vLLM Semantic Router 85ec9a3](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/classification/builtin_recipe_policy_test.go) · `local/vsr/vsr.tgz` | 32 | 40 | MoM V1 Balance 的 33 个场景、4 个指定工具场景、投影与配置校验、配套 DSL 和 YAML 一致性 |
| [gh-aw-firewall 3381f70](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/route_test.go) · `local/survey05/gh-native/awf.tar.gz` | 35 | 490 | `route_test.go`、`heuristics_test.go` 和 `table_test.go` 的全部普通测试，包括 419 个标签一致性子测试 |

本机 Go 1.27.5 Windows amd64 实跑全部通过，零跳过。顶层测试和子测试分开计数。[表与服务一致性测试](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/table_test.go) 在函数内部遍历三个 cost 配方各 240 格，按原始候选集核对显式模式、自动模式与 `Table.Route` 的结果。循环次数不另计。上述数字均为代码测试数量。

## 复核边界

- 脚本核对两个归档的 SHA-256，仅读取原始文件。vLLM 所需的 `local/survey05/vllm-deps/pkg/mod/cache/download` 复制到临时目录。禁用依赖下载、VCS 和工具链自动切换。测试源文件、编译缓存和辅助声明均在临时目录内。测试失败、跳过、数量不符或重复都会报错。
- vLLM 使用 `config/recipes/built-in/latest/mom-v1`。上游以预设信号驱动原始投影和决策引擎，覆盖未知信号、编程、长文本、图像、工具循环与纠错优先级。完整分类服务缺少 Envoy、OpenAI Go、向量数据库等离线依赖，仅编译相关源码。未使用的分类器字段以空类型声明，混合文件只摘取原始辅助声明。缺少的 `go-cmp` 只在 DSL 字节比较已失败时生成差异消息，此处用遇调用即失败的占位实现。
- AWF 开启 `GOEXPERIMENT=jsonv2`，保留上游 `validate-data` 与 CLI 测试辅助函数。启动服务和联网健康检查的入口一旦被调用即失败。两组被测函数和测试断言均按原文保留。
- 本次未验证真实语义分类准确率、Luna 三档映射、完整在线服务、容器或 SWE-bench 成绩。未调用付费模型。
