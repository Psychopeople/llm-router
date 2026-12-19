# Switchyard 阶段路由与直接分类的前缀对照

本检查针对 `survey05n` 已部署的 [stage05.rs](stage05.rs) 和 [冻结清单](../versions.json)。上游版本为 [Switchyard 91549522](https://github.com/NVIDIA-NeMo/Switchyard/tree/91549522e52d991d1a3cf3bc89d41a10f8a89ff1)。只构造合成的 mini-SWE 消息，跳过模型推理、容器执行与判分。不要把下表中的选档次数、分数当作 50 题的通过率或费用数据。

## 复查方式

使用 Python 3.10 或更新版本，保留断言。以下命令在 `research/pro-v2-luna` 下运行。

~~~sh
# 任何平台，直接检查实验代码生成的摘要和两条格式重试分支
python -B survey/stage_native/prefix_check.py --projection-only

# Linux，运行冻结的原生 Stage 和 Direct Classifier
python3 -B survey/stage_native/prefix_check.py local/survey05/stage05

# Linux，额外走一次正式 Survey.decide → libsy → 本地模拟答复的完整交互
python3 -B survey/stage_native/prefix_check.py local/survey05/stage05 --adapter-dir survey
~~~

脚本也可独立放在 Linux 的实验目录外运行。将可执行文件参数设为 `/path/to/survey05n/stage05`，将 `--adapter-dir` 设为同一个扁平部署目录。脚本校验部署后的 SHA-256 为 `0e0b61fbf61620e5974d69f7f884f8c0d5c47ffe338ffde91b5fee8872bfd549`，与 [重建说明](README.md) 所列去符号前的摘要有区别。测试在内存中替换 [routing.post](../routing.py)，检查即将发给 Open-Jev 的问题和正文，返回确定性选择。其余问答校验、档位映射、摘要指纹及状态保持均运行现有实现。

## 验收记录

2026-12-20 在 llm-router-1 上使用正式部署的二进制和实验适配器运行 [prefix_check.py](prefix_check.py)。Windows 工作区也单独通过摘要和格式重试检查。

| 检查 | 实测结果 |
| --- | --- |
| Stage | 20 个前缀全部通过。回退分数为 0.377541 和 0.731059，中途提交样例的写入比例为 0.333 |
| Direct | 9 个交互前缀通过，另有 1 个非法选择按预期被拒绝。可补全的窗口保留题面及 11 条消息，无法配对时保留题面及 10 条消息 |
| 摘要 | 9 组状态与 2 个重试保护检查通过。题面、命令、输出和截断规则符合下表 |
| 正式适配器 | 4 次请求中的 3 次收到确定性的模拟判别答复，1 次重试复用前档。问题一致，正文已替换，网络调用为 0 次 |

## Stage 的实际决策边界

三档池依次为 Low、Medium、High，锚点为 0、0.5、1。原生 [StageClassifier](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/stage.rs#L854-L994) 先检查保持与强制升级，再用 [TargetPool](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/target_pool.rs#L70-L144) 判断分数离分区边界有多远。0.5 阈值对应两个含端点的模糊区间。该配置没有二次判别器，[FallOpen](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/stage.rs#L132-L169) 按 `EfficientFirst` 选择分数两侧较低的锚点。

| 合成前缀 | 原生选择 | 可以验证的行为 |
| --- | --- | --- |
| 仅开局 | Medium · dimensions | 0.5 正好是中间锚点，直接选档 |
| 同批编辑与一次断言失败 | Low · fall_open | 约 0.377541 落在 [1/6, 5/12]，从普通中档分区向下回退 |
| 单次断言失败 | Medium · fall_open | 约 0.731059 落在 [7/12, 5/6]，从普通高档分区向下回退 |
| 切到 Low，连续两条格式提示，随后同批三个结果中出现严重错误 | 两个批次仍为 Low · efficient_hold，第三批 High · override | 一批只消耗一次保持，格式重试不消耗。测试使严重错误仍在最近三个结果中 |
| 严重错误升到 High，随后三个只读批次 | 前两批 High · capable_hold，第三批 Medium · fall_open | 端点保持期间跳过判定，释放时严重错误已滑出窗口 |
| 刚回到中档，随后写入，再遇严重错误 | Medium · pool_hold，随后 High · override | 中间档保持可由严重错误打断 |
| 调用与结果顺序相反，成功读取文件内容包含 MemoryError | Medium · dimensions | 用 ID 区分检索内容和执行错误。若把读取结果的 ID 换成陌生 ID，原生失去检索豁免，转为 High · override |

[传输层](stage05.rs) 每行新建路由器，并按开局和连续工具结果批次重建保持。检查在同一进程首尾重复开局，确保两个前缀互不污染。表中分数取自 `(1 + diagnostics.signed_score) / 2`，表示路由需求位置。仅 `dimensions` 的这组用例要求原生证据同时携带分数、置信度与阈值。保持时的诊断由适配器单独重算，不能据此推断该请求依据这些信号完成了评分。

## Direct Classifier 实际收到什么

[上游 DirectClassifier](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/llm_class/decision.rs#L281-L390) 生成三选一问题，选项依序为 `low`、`medium`、`high`。测试逐字段核对指令、选项说明、顺序与最终档位，并要求非法答案显式报错。正式 [Survey.decide](../routing.py#L145-L172) 复用原始问题，检查原生正文非空后将 [统一摘要](../routing.py#L61-L78) 作为判别正文传入。主模型消息未被改写。

| 边界 | 原生 DecisionRequest.input | 正式送给 Open-Jev 的 text |
| --- | --- | --- |
| 任务与模板 | [OpenAI 解码器](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/switchyard-translation/src/codecs/openai_chat/buffered.rs#L121-L174) 将前导 system 分离，保留完整首条用户消息及模板 | 优先提取 `<pr_description>` 内的正文，否则用首条用户文本。开局最多 780 个字符，后续 465 个字符 |
| 历史范围 | [原生窗口](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/llm_class.rs#L95-L157) 默认在题面外保留最近 10 条消息。首条结果需要更早的调用时扩展到 11 条，若无法配对则退回 10 条 | 统计 assistant 消息数，附最新一批状态标签，最多 90 个字符。只展开最后两条结果，不展开历史推理或旧批次 |
| 命令与工具 ID | 调用块和结果块均保留 ID。工具结果按上游协议表示为 user 角色下的 tool_result，保留原结果顺序 | [工具取证](../../dynamic/evidence.py#L98-L132) 通过 ID 关联命令。摘要不带 ID，陌生 ID 对应空命令和 unknown 状态。命令上限 100 个字符，输出上限 178 个字符 |
| 长结果 | mini 截断后，将可见的 output_head 与 output_tail 一起放入进程状态头之后 | 截断结果只取 output_tail。各段压缩空白，超限文本保留首尾，中间替换为 ` ... `。完整摘要最多 1,500 个字符 |
| 格式重试 | 单独探测 Direct 时，格式提示可成为普通 user 文本。Stage 保留已有档位 | 实验在两组均先检查 FormatError，沿用前档，不调用 libsy 或判别器。成功恢复后才再次决策 |

三个工具同批返回的样例把严重错误仅放在最后一次执行结果的可见头部。单独运行 Stage 可以看到该错误。Direct 的原始输入也有头部，但本次实验提交给 Open-Jev 的摘要只保留尾部和非零退出状态。判别时可用的证据确有差异。该检查验证传输行为，无法据此判断差异对真实模型通过率的影响。

## 中途提交样例的适用范围

合成批次依序声明文件读取、提交、写文件，只有第一条普通工具观察。刻意把这一不完整前缀送入两条原生路径，检测能否区分声明与执行。

- [原生 ToolSignals](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/tool_signals.rs#L1177-L1281) 以声明的工具调用统计读写，以实际结果统计错误，两个滑动窗口[单独计算](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/tool_signals.rs#L1443-L1529)。因此未执行的写入也会增加生产活动指标，结果数仍是 1。
- 原生 Direct 输入保留全部声明和仅有的一条观察。统一摘要只展开有结果的读取。
- [正式执行入口](../worker05.py#L30-L40) 仅在下一次模型请求前决策，[正式回放](../replay.py#L50-L55) 只读取真实请求之前的前缀。正常提交终止后无下一次模型请求。合成样例用于识别接口边界，不能把它计为真实实验多发的一次请求。

## 用真实历史拆开返回码与正文的作用

[stage_replay.py](../stage_replay.py) 针对每个已经判分的阶段路由会话，在原机调用同一个冻结 Rust 二进制两遍。输入是当次请求之前的完整可见前缀。先重放原始转换，要求档位、原因、证据及诊断与正式日志完全一致。第二遍把历史中每条工具返回的退出码头去掉，保留工具调用顺序、调用 ID、用户和模型的内容，以及原始可见输出。截断回复沿用 Rust 实现的头尾连接方式。若输出本身嵌套新的退出码对象，会拒绝比较，避免隐式加回退出码。格式重试沿用前一档，单独排除。

对照变动覆盖整个可见前缀，早期状态造成的后续保持也会计入差异。不能把一次换档差异直接归给当前最新的错误。对照没有再次运行主模型，不会生成新补丁或新判分。

在 `research/pro-v2-luna` 运行 `python -B -m survey.stage_replay`，可另传执行节点编号进行局部检查。完整报告要求逐一核对 [工具观测对照表](../stage_observations.csv) 与 [原生回放](../replay.csv) 的用户会话、请求、输入和轨迹摘要。评分出现差异的次数、最终选择改变的次数及方向分别计算。
