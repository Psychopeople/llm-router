# CodeWhale 原版 Rust 单测的离线核验

在 [CodeWhale c6db6999](https://github.com/codewhale-hq/Codewhale/tree/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab) 上验证 dual、saving 和 catalog 三组复用的路由逻辑。2026-12-20 本机两次运行均为 **23 项通过，0 失败，0 忽略，0 过滤**。其中 9 项无需候选清单，14 项依赖固定清单。这些数字仅统计上游原有的 Rust 单元测试，不含本项目的 Python 或 Rust 适配测试，也不代表 SWE-bench 通过率。

| 原版单测所在文件与行号 | 清单 | 通过 | 验证范围 |
| --- | --- | ---: | --- |
| `auto_reasoning.rs` 37–40、`reasoning_preference.rs` 629–670 | 无 | 3 | 默认 High、官方档位拼写和非法值 |
| `model_routing.rs` 2557–2571、4458–4468 | 无 | 2 | 当前会话模式进入分类提示、Token 字段与费用原文 |
| [client/system_one.rs](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L578-L641) 578–641、767–793 | 无 | 4 | 问题与回答形状、无效值、无效策略回答仍保留用量 |
| [model_routing.rs](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L4276-L4395) 4276–4395 | 固定 | 4 | 节费门槛两侧、显式弃权、异常字段、无效选项 |
| `model_routing.rs` 2603–2630、2758–2873、3017–3087 | 固定 | 6 | 候选提示、模型与服务商匹配、不可用候选、跨服务商限制 |
| [model_inventory.rs](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_inventory.rs#L2154-L2264) 2154–2264、2690–2711 | 固定 | 4 | 清单范围、认证与失败详情过滤、最小置信度的边界和默认值 |

上游节费测试给出 0.90 的置信度，strong 概率 0.70 时 saving 选 fast，0.80 时选 strong。关闭节费后，0.70 也会选 strong。这个测试区分了分类置信度和 strong 概率，未穷举 0.75 边界。单模型三档投影的效果仍应从独立实验数据判断。

## 复现

从 `research/pro-v2-luna` 运行。使用 Python 3.11+、[原有构建](README.md#构建)的本地缓存和同一 Rust 工具链。实测为 Windows GNU Rust 1.90.0，依赖为锁文件中的 serde 1.0.229 和 serde_json 1.0.157 及其传递依赖。

```bash
python -B -m survey.cw_native.upstream_tests --scratch local/survey05/cw-native
```

- 默认读取 `local/survey05/Codewhale.tar.gz` 和 `local/survey05/cw-native/crate/target/release/deps`。可用 `--archive`、`--deps` 和 `--rustc` 指定其他路径。测试器不会下载或重新构建依赖，缺失时直接报错。
- 加 `--manifest` 可将源码版本、归档摘要、21 段源码和 23 个测试的文件名、行号、SHA-256 输出为 JSON，测试日志转向标准错误。
- [upstream_tests.py](upstream_tests.py) 先核对归档与原有文件摘要，调用 [prepare.source](prepare.py) 重建并核验原实验 21 段源码。拼接后的 `upstream.rs` SHA-256 为 `4eb60ada15fa434cb114a6518f1ab349a6bb0218134b4f4ef30fe33305571f87`。测试函数按归档的完整字节区间读取，保留原属性、正文和断言，分组只调整模块与导入路径。
- 测试器在私有临时目录用 `rustc --test` 编译，检查实际列出的测试名，再逐一核对运行结果。任何缺失、跳过、过滤或失败均返回非零状态。临时目录含上游 [MIT 许可](LICENSE-CodeWhale)，退出后自动清理。未调用模型、API 或评测服务。

## 核验边界

[upstream_fixture.rs](upstream_fixture.rs) 提供最小配置类型、测试目录和固定候选。候选名称来自同一版本的 `catalog_corrections.json` 和 `provider_descriptors.json`。DeepSeek、Z.ai、Wanjie Ark 的候选同时提供，OpenAI 只提供身份。候选预置为可尝试，部分上游单测自行把候选标为不可用。服务商范围过滤、回答解析、节费门槛、置信度与弃权判断保留上游代码。此处没有验证真实凭据、别名解析、服务探活和动态候选发现。

为执行协议单测，测试器还直接提取了上游 [valid_decision_response](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L452-L522) 等辅助函数。官方完整回执要求有效的模型名和完整用量。[正式实验](main.rs) 使用 [本地 Open-Jev 的 answers](__init__.py)，直接调用 `decision_attempt_from_response`，未经过这一整套客户端校验。上游测试使用原有的模型对和示例回执，仅验证对应逻辑。

21 段源码已全部编译，未做覆盖率测量。上游双问请求体在异步调用链使用，本组没有单独调用 `decision_request_body` 的原版纯函数单测。依赖完整客户端的脱敏、网络传输、计费结算、影子决策和真实模型切换也未运行。原有的[清单边界测试](CATALOG.md)与[实验适配测试](test_native.py)仍独立计数。
