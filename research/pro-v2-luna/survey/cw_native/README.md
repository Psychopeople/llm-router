# CodeWhale 原版 Rust 决策函数

这里为 Pro V2 的 dual、saving、catalog 三组编译 [CodeWhale c6db6999](https://github.com/codewhale-hq/Codewhale/tree/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab) 的路由函数。求解器仍由既有 mini-SWE-agent 驱动。旧版 [cw.py](../cw.py) 仅供离线对照。

## 使用范围

[prepare.py](prepare.py) 校验八个 Rust 文件、Cargo.lock 和 [MIT 许可](LICENSE-CodeWhale)，再从固定行区间逐字节提取 21 段源码。输出清单 manifest.json 记录版本、文件、行号和 SHA-256。Cargo 依赖包的版本和校验值来自同一份上游锁文件。

| 实验环节 | 编译执行的上游实现 | 适配边界 |
| --- | --- | --- |
| Jev 两问 | [decision_request_body](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1596-L1669) | 按原文使用 tier 和 thinking，保留 what 与 not_for 选项结构。只调整 JSON 键顺序，以匹配源码声明的选项顺序。 |
| 决策响应 | [SystemOneResponse 解码](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/client/system_one.rs#L130-L261)、[validated_choice 与 decision_attempt_from_response](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L1811-L2005) | 本地 Open-Jev 提供概率、所选项和置信度，按上游响应字段送入原版校验。Jev 无供应商费用回执。 |
| 候选清单 | [router_context_json](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_inventory.rs#L974-L1032)、[提示词构造与答复解析](https://github.com/codewhale-hq/Codewhale/blob/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab/crates/engine/src/model_routing.rs#L2007-L2134) | 仅登记 openai/gpt-6-luna，最大输出按实验设为 16,384。上下文窗口缺少验证，用 0 和 unverified 标记。不开清单节费选项，不允许其他服务商。 |
| 适配层 | [main.rs](main.rs) 与 [Python 接口](__init__.py) | 补齐隔离的库存、能力标签及客户端类型，跳过真实供应商连接和 shadow gate。状态仅含统一摘要中当前可见的题面与工具证据。输入必须在调用前完成敏感信息清理，Rust 客户端占位层不另做脱敏。 |

原始 Jev 路径要求有可用的快慢模型对，本实验将其作为两级虚拟能力，继续沿用 [事先确定的单模型投影](../cw.md)。fast 档对应 Low、Low、Medium，strong 档对应 Medium、High、High，均按 off、high、max 的顺序。分类置信度小于 50% 或弃权，按已声明的默认层级回退，dual 回到 strong，saving 回到 fast。只有上游接受了层级建议，且 strong 概率不足 75% 时，saving 才会出现有效的节费门控。两者用 `tier_accepted` 和 `gated` 分开统计。思考建议不可用时由原版 Auto 补入 high。以上概率反映分类选择，不预测修题通过率。

catalog 继续使用 off、high、max 到 Low、Medium、High 的直接映射。与早期 Python 模拟相比，原版解析器可从围栏文本中取 JSON、接受 effort 或 reasoning_effort 键及官方别名。若模型与服务商有效、思考档位缺失或无法识别，保留 `thinking = null` 并按普通推理映射到 Medium。解析出的其他有效档位中，minimal 和 low 对应 Low，medium 和 auto 对应 Medium，xhigh 和 ultra 对应 High。未登记目标或解析失败抛出 `ValueError`，留给外层记录分类器回执和回退。

## 构建

在 `research/pro-v2-luna` 下执行，准备阶段需要 Python 3.11+，首次需下载固定版本源码和 11 个依赖包。后续可复用已校验的依赖缓存。编译需要 Rust 1.88+，实测工具链 1.90.0。

```bash
mkdir -p local/survey05
curl -fLsS https://codeload.github.com/codewhale-hq/Codewhale/tar.gz/c6db6999fe5a516ddb2d6a38f6fdc50e032985ab -o local/survey05/Codewhale.tar.gz
python -B survey/cw_native/prepare.py
(cd local/survey05/cw-native/crate && cargo build --release --offline)
python -B -m unittest -v survey.cw_native.test_native
```

跨机器部署可以只传 `local/survey05/cw-native/cw-native-source.tar.gz` 到空目录。在目标机运行 `tar xzf cw-native-source.tar.gz && cd crate && cargo build --release --offline`，把 `target/release/cw-native` 放在 Python 模块同目录或其父目录，也可用 `CW_NATIVE_BIN` 指向可执行文件。构建包带上游许可，二进制不纳入 Git。缺少可执行文件时离线单测会显示 skipped，正式运行接口会报错，不能当作原版实测。

## 接口

```python
from survey import cw_native as cw

q = cw.questions()
s = cw.state(text)
# Open-Jev compile_request(s, q) + inference + format_response -> answers
decision = cw.select(
    {k: a["probabilities"] for k, a in answers.items()},
    saving=arm == "saving",
    confidence={k: a["confidence"] for k, a in answers.items()},
    choices={k: a["choice"] for k, a in answers.items()},
    abstained=[k for k, a in answers.items() if a.get("abstained")],
)

messages = cw.catalog(text)
# Send those messages to the separate classifier only.
decision = cw.parse(classifier_text)
```

正式使用应传入 Open-Jev 原生 confidence。为兼容仅含分布的历史离线接口，省略 confidence 时采用最大选项概率并记录 `confidence_source=winning_probability`。两种定义下的回退次数不可直接比较。单测检查原始模板指纹、4,000 字符截断、双维投影、弃权和置信度、清单解析、10,001 个整数基点的节费判断。

### 首次用户请求的输入对照

[原始消息复核](../native_turns.py) 将同一题真实的首条用户消息交给上游 `decision_request_body`，包括所有换行。程序检查该函数是否按 4,000 个 Unicode 字符截断和追加省略号。统一摘要只作配对参照，不附加到原生输入。分别用关、开节费门槛的 Rust 选择器处理相同的原生两问分数。见 [逐题表](../native_inputs.csv) 中的 dual、saving 行和 [复核流程](../RUNBOOK.md)。
