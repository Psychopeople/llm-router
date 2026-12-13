# Step 06 官方执行循环复测

本目录为独立入口。此前的 [五题实验](../pilot/README.md) 继续使用原来的代码和清单。

## 试验设计

- 同一批 [五道题](../pilot/cases.json)，沿用每道题原来的机器、镜像 ID、基础提交、执行顺序。每组使用新容器和新会话。三组共享 mini-SWE-agent 2.4.6 内置的 `swebench.yaml`，启动时按 SHA-256 检查。P2 原样使用两个模板，P3 和 P4 分别在系统说明末尾附加上一轮的 [DevSkills](../live/prompts/devskills.txt) 或 [OpenAI 指导](../live/prompts/openai.txt)。后两者都是本项目的适配文本。
- 直接运行上游 [DefaultAgent](https://github.com/SWE-agent/mini-swe-agent/blob/v2.4.6/src/minisweagent/agents/default.py)。使用原生工具解析、错误说明、观察模板、三次连续格式错误上限和 Docker 提交判断。允许单次响应包含多个 Bash 调用，由官方循环顺次执行。若中途触发提交，后续调用不会执行。记录每次实际调用的返回状态，同一回复只产生一份进度记录和一笔费用。没有自动提交、搜索提示、补丁预览或额外的上下文清洗。
- [执行适配](executor.py) 保留会话标识、进度探针、费用记录、离线容器、镜像检查和上一轮预算。计数单位是模型请求，包括格式错误。每题 30 次请求、1,800 秒、0.10 美元估价阈值，单次上限 16,384 输出 token。阈值在下一次请求之前检查。实际连续格式错误上限以轨迹的 Agent 配置为准，网关复用的旧预算清单中该项由上游默认值 3 取代。
- 网关和执行机沿用同一个冻结版本的 auto-progress v2 与 gpt-6-luna。计价按每百万 token 的美元单价，普通输入 0.10、缓存读取 0.01、普通写入 0.125、长时写入 0.25、输出 0.50。推理已计入输出。数据来自网关用量回执和冻结价表，没有核对最终供应商账单或加入机器租金。

## 进度同步

[补丁](progress.patch) 只在这次研究使用的非流式 Responses 转 Chat 调用中处理已成功送达的 `incomplete` 响应。单独保留尝试 ID、重试序号、用于校验进度的步骤位置和上次有效进度。只有完整成功的响应才能更新已完成轮次、档位历史、缓存状态和冷却。网络中断、上游失败和不匹配的记录不会获得新的有效关联。原来的会话、版本和顺序检查继续生效。

[启动校验](gateway.py) 会校验冻结源码清单和文件摘要，按需对独立的网关副本应用补丁，再核对三个文件的内容。工作区内其他实验和共享网关不会自动切换。首次实测在启动前对隔离副本应用了相同补丁，随后加入自动安装。已核对线上和本地校验副本的三个文件内容，统一换行后完全一致。

## 复现

在 Linux 上为本轮新建独立目录。使用 `experiments/step04-v2-12x2-20261212T1044Z` 的 `source.txt` 和 `frozen` 源码副本，后者放入新目录的 `code`。并列放置本项目的 `studies/step06/{live,pilot,holdout,native}`。只在网关机使用原有的凭据配置。工作机使用上轮相同的 Docker 镜像与离线数据集缓存，依赖包括 mini-SWE-agent 2.4.6、LiteLLM 1.113.2、SWE-bench 5.0.2 和 datasets 5.2.0。

1. 在网关目录用网关环境执行 `python native/run.py gateway`。将生成的 `manifest.json` 复制到各工作机的同名运行目录。从上次实验中复制各机的 `pins`，保存旧的镜像 ID 和环境指纹。用仅监听回环地址的 SSH 转发连接网关 23569 端口。
2. 在各工作机的 SWE 环境配置本地 `HF_DATASETS_CACHE`，设置 `HF_HUB_OFFLINE=1`、`HF_DATASETS_OFFLINE=1`、`LITELLM_LOCAL_MODEL_COST_MAP=True`、`MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT=1` 和独立的 `MSWEA_GLOBAL_CONFIG_DIR`。先执行 `python native/check_executor.py` 和 `python native/run.py prepare --host HOST`。
3. 生成命令为 `python native/run.py run --host HOST`，会产生模型费用。官方判分使用 `python native/run.py score --host HOST`，可同步等待生成。用 `python pilot/recheck.py HOST` 再解析原始日志。全部生成完成后在网关目录创建 `fleet/finished` 结束服务。
4. 离线复核时，将网关与工作机的清单、`fleet/routing.jsonl`、`pins`、`runs`、`scores` 和 `evaluation/logs/run_evaluation` 分别置于 `snapshots/HOST`，保留原层级。将工作机包内的原始 `swebench.yaml` 置于 `snapshots` 根目录。项目根目录运行 `python -m studies.step06.native.audit SNAPSHOTS NEW_OUTPUT` 重算 CSV。原始快照留在本地忽略目录。
5. 用隔离网关的 Python 在运行目录执行 `python native/check_sync.py` 检查首次重试、连续重试、中途重试、错误 ID、上游失败和状态隔离。执行 `python native/replay.py OLD_SNAPSHOTS` 检查旧的 167 次请求。两项检查使用模拟上游，不请求真实模型。重放保持旧动作和回执顺序，不能估算改变路由后模型会如何回答。
