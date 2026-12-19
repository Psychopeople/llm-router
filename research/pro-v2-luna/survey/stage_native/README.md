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
