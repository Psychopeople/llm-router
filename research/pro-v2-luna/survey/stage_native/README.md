# Switchyard 官方 Rust 接入

本目录使用 [Switchyard 91549522](https://github.com/NVIDIA-NeMo/Switchyard/tree/91549522e52d991d1a3cf3bc89d41a10f8a89ff1) 的 `switchyard-libsy`、`switchyard-protocol` 和 `switchyard-translation`。接口程序只负责传递 mini 消息、配置档位、转发外部决策和输出官方选档。它没有主模型客户端。

## 重建

从 [固定源码归档](https://codeload.github.com/NVIDIA-NeMo/Switchyard/tar.gz/91549522e52d991d1a3cf3bc89d41a10f8a89ff1) 下载到 pro-v2-luna/local/survey05/Switchyard.tar.gz。使用 Python 3.10 以上版本，从 pro-v2-luna 目录运行。

~~~sh
python -B survey/stage_native/prepare.py --package
~~~

程序检查归档 SHA-256 `7bbec1acb11934d0c2c00d5a3ddb0246cfb36334de1bb0be6aa92704ae8832bf`。它在 local/survey05/stage-native 中保留上游 Rust 源码、Cargo.toml、Cargo.lock、许可证和 NOTICE。仅跳过仓库根目录自动指定工具链的 rust-toolchain.toml，避免触发 rustup 自动安装。新增的 libsy example 使用已有依赖，仓库根目录新增 check.py。转移到 Linux 时可以直接解压 local/survey05/stage-native.tgz 到空目录。

在构建目录运行下列命令。上游声明 Rust 最低版本为 1.96.1，另需系统链接器。开发模式关闭调试信息可以降低内存占用，打包时沿用上游锁文件。上游 .cargo/config.toml 使用 x86-64-v3 指令集，混合主机可以统一设置 RUSTFLAGS="-C target-cpu=x86-64" 后重新构建。

~~~sh
CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0 \
  cargo build --locked -p switchyard-libsy --example stage05 -j 2
python3 -B check.py target/debug/examples/stage05
~~~

自检以本地模拟的目录分类选择驱动原版路由，不调用 Open-Jev 或 GPT-6 Luna。覆盖 16 个 Stage 前缀、Low / Medium / High 三个直接选择、非法候选拒绝和一次交互式问答。输出可执行文件的 SHA-256。

本轮实际构建使用 Rust 1.96.1 和静态目标 `x86_64-unknown-linux-musl`。在上面的 Cargo 命令增加 `--target x86_64-unknown-linux-musl`，对应的自检路径改为 `target/x86_64-unknown-linux-musl/debug/examples/stage05`。Linux 端上述检查全部通过。去符号前二进制 SHA-256 为 `6a03f6a6d2bb015544520cf7a506853f30ed17a8629ca46a14fd9b76b422b1c8`，实际部署摘要以最终文件为准。

## Stage

命令为 `stage05 stage`。标准输入每行传一个完整的可见消息数组，也可传含 messages 键的对象。输出每行一个 JSON，effort 从 RoutingOutcome.selected_model_id 取得，reason 取自上游决策证据。upstream 包含官方证据，diagnostics 包含最后一批工具的独立信号读数。保持状态可能绕过评分，这时诊断分数不参与选档。

每行构造一个新的 [StageRouter](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/stage.rs#L286-L326)，按首条用户消息及每个连续工具批次的结尾依次调用官方 [drive](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/core/algorithm.rs#L799-L810)。同一行内使用同一会话来恢复上游保持计数，行间不共享状态。重试保留上次决策，不为格式修复额外消耗保持次数。重建会计入运行时延。

- 以原版 [TargetPool](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/target_pool.rs) 配置三档，省略位置，使用默认等宽分区。选择 efficient_first 和建议阈值 0.5，保留最近三个工具结果、换档后保持两次请求的默认配置。
- [工具信号](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/tool_signals.rs)、[阶段评分与强制切换](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/stage.rs) 和回退均直接执行上述版本的源代码。
- 协议适配只保留 role、content、tool_calls、tool_call_id 和显式 is_error。把 mini 输出中的 returncode 与可见结果转换为上游识别的进程状态头和 Output 段。若结果被截断，只传可见首尾。排除 extra.raw_output。只把最终档位送回主执行器。

## LLM Classifier

命令为 `stage05 classifier`。配置 [DirectClassifier](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/llm_class/decision.rs#L281-L390) 三个命名候选 low、medium、high，各映射到对应执行档位。使用 EveryRequest 和默认 10 条最近消息窗口。上游保留最初任务并按工具 ID 补全边界。判别服务使用外部 Open-Jev。选择不在候选内时返回 error，不自动转给其他模型。

1. 输入一行含 messages 的 JSON。程序输出上游 DecisionRequest 中的 input 和 questions。采用 Open-Jev 的 choice/criteria 结构，保留原始指令、顺序与选项描述。input 可能含可见题面和工具文本，公开记录只保留摘要。
2. 调用方将模型的选择写回一行，例如 `{"target":"medium"}`。原版分类器校验回答并路由。程序输出 effort、reason 与 upstream。
3. 在已保存分类结果的重放中，也可以同时传入 messages 和 target。此时省去在标准输出发送问题的步骤，候选识别和实际选档仍经相同的原版调用。调用方须检查 error 并拒绝把失败算成有效路由。

类别表示同一个 GPT-6 Luna 的三个推理档位。判别模型的推理、输入长度限制与网关调用均由实验宿主负责。此前的 [Python 参考实现](../stage.py) 仅用于解释和离线对照。

## 逐题保留原版 Stage 状态

正式运行使用前文的全量回放。这里验证未来可以怎样消除重复计算。先在上游锁定版本的独立源码副本中运行库测试，再编译一个额外的 example。以已准备离线依赖的 Linux x86-64、Rust 1.96.1、musl 为例。工作区路径应指向上述新副本，不能在共享仓库里直接改源码。

~~~sh
# 从 pro-v2-luna 目录运行，SY 为解包后的 Switchyard 根目录
python3 -B survey/stage_native/session_build.py "$SY"
(
    cd "$SY" || exit 1
    export CARGO_BUILD_TARGET=x86_64-unknown-linux-musl
    export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
    cargo test --frozen -p switchyard-libsy --lib -j 2 -- --test-threads=2 &&
    cargo build --frozen -p switchyard-libsy --example stage_session -j 2 &&
    strip target/x86_64-unknown-linux-musl/debug/examples/stage_session
)
python3 -B survey/stage_native/check_session.py "$FROZEN_STAGE05" "$SY/target/x86_64-unknown-linux-musl/debug/examples/stage_session"
~~~

本次 `switchyard-libsy --lib` 全部 503 项通过，0 失败、0 跳过。包含 200 项直接位于 stage、llm_class、util::stage、util::tool_signals 和 util::target_pool 模块。原始测试日志 SHA-256 为 `26c62e9fdd8c6b789347fefe30d6838d060b83a3b83be259a0d7d797e363df2e`。范围限于该 Rust 库的单元测试。

[构建脚本](session_build.py) 先校验锁文件和原有 [stage05.rs](stage05.rs)，把原文件逐字嵌入单独的 example，再加入 [会话传输层](session.rs)。生成源码的 SHA-256 为 `f94d24475f65e7c0fe9f2a6553f6dc8c36c9f1a6e958e99a3f61732f166be7dc`。本次去除符号的文件摘要为 `b9b0f9759b34e49aba6d47a72290f8902920a332d5989a236530521289193e5e`。其他构建目录或工具链产生的二进制可能有不同摘要，不能据此覆盖已归档的结果。

~~~python
from survey.stage_session import StageHost
from survey.native_adapters import visible

host = StageHost(binary, expected_sha256, visible)
with host.episode(session_id) as episode:
    for prefix in official_request_prefixes:
        decision = episode.decide(prefix)
~~~

每题用独立进程。传入 32 位小写十六进制会话 ID 和每次请求前的完整可见消息列表。开局只接受 system 和 user，后续一次接收一个完整工具批次。工具结果必须在同一批内按调用 ID 一一对应。Python 检查已见前缀未回写，Rust 检查序号、会话和批次。新增消息只转换一次，仍将当前完整上下文交给原版 `drive` 和 `StageRouter`。格式重试沿用已有决定，下一次将格式修复消息一起发给 Rust。传输失败后关闭会话，无自动重发。不用于 Direct Classifier。

[原生对照](check_session.py) 逐项比对 4 条合成轨迹共 21 次原版决定及诊断，另检查 11 个非法输入。后续 [历史回放](../stage_session_replay.py) 在原执行机上比对真实请求。两侧在同一题内均常驻，用题号与请求位置交替决定先测哪条路径。导出只含摘要与计数，见 [stage_session.csv](../stage_session.csv)。

## DirectClassifier 实际取了哪些消息

本轮给 Rust 的是当时可见的整个前缀。模型看到的正文由 [DirectClassifier](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/llm_class/decision.rs#L324-L369) 和 [trim_messages、window_start](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/llm_class.rs#L95-L158) 选取。上游取首条任务和最近 10 条消息，在工具结果与对应调用可能分离时向前扩展。本批 P2 的首条系统消息在协议解码后不在 `DecisionRequest.input` 列表内。这里的消息数从第一条用户消息开始计算。

| 输入检查 | 结果 |
|---|---:|
| 50 题中真正调用判别器的次数 | 636 |
| 省去部分早期消息 | 359 次，涉及 47 题 |
| 为保持工具配对而扩展窗口 | 125 次，最多多保留 4 条 |
| 既省去早期消息又向前补齐工具 | 114 次 |
| 用保留窗口重新构建后，状态与问题逐项相同 | 636 次 |

例如第 13 题第 38 步，从用户题面开始已有 81 条消息。上游取 11 条，保留了最近 5 个工具返回。正式实验仍使用有界摘要。离线模型接收上游选出的消息窗口，在分词后检查三个候选的最大长度，超过 4,096 时不打分，也不再裁剪。

在 `research/pro-v2-luna` 下运行 `python -B -m survey.direct_windows`。[复核器](../direct_windows.py) 先校验部署文件与归档轨迹 SHA-256，再调用冻结的原版选择器两次，核对实际保留的工具 ID、首条任务和近期消息。第二次只传首部和已确定的后缀。全量证明绑定会话、题目、请求、原生窗口及两类输入哈希，脱敏后见 [direct_inputs.csv](../direct_inputs.csv)。原始窗口、工具文本和题面都不写入公开数据。

本次第一轮离线打分启动时已有输入哈希，独立的窗口验证是在推理期间补做的。所有 636 份原输入和第二次提取均已匹配。新入口会在打分前独立核验，发布时还会对比实际打分记录。负对照同时替换输入和自报哈希时必须失败。

## HTTP 大小限制与模型长度限制

[配对记录](../direct_contrast.csv) 中有 526/636 份原生窗口超过旧服务的字符或字节限制。按实际候选分词，另有 502/636 份超过模型的 4,096 Token 上限。两组有重叠，不能相加。

| 原生窗口 | 旧接口能接收 | 超过旧接口限制 | 合计 |
|---|---:|---:|---:|
| 能送入模型 | 109 | 25 | 134 |
| 超出模型上限 | 1 | 501 | 502 |
| 合计 | 110 | 526 | 636 |

`python -B -m survey.jev_window` 在断网环境中用原版 Jev 编码器重新检查所有窗口。134 份传给比对函数的内容与原文逐字一致，502 份在进入回调前被明确拒绝。这里不加载分类权重。原生回调的接法见 [System One](../SYSTEMONE.md)。[接口复核](../native_http.py) 另将这 134 份输入与本地判别得分送入原版服务，全部保留本地的选档，包含原先传不进去的 25 份。单改传输上限做不到覆盖其余 502 份。
