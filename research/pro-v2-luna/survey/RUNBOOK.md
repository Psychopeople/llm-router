# 实验 005 运行与复核

[设计及调整](PLAN.md) · [运行版本](versions.json) · [上次两组结果](../dynamic/EXPERIMENT.md)

本页针对已经准备好的 Pro V2 集群，运行目录为 `research/pro-v2-luna`。新环境还需要实验 001、002、003、004 的冻结文件与判分环境。严禁把已经开始的 `survey05n` 当作新运行目录。实验 005 使用 GPT-6 Luna 的 Low、Medium、High 三档。只有独立的 CodeWhale 清单分类请求使用 None。输出的 API 费用由回执用量和实验单价复算，未包含机器租金。

## 1 · 只读复核

### 只用公开导出表复算

在 `research/pro-v2-luna` 里运行 `python -I -B survey/verify_export.py`。只用 Python 标准库和仓库内的题单、镜像清单、历史 [pairs.csv](../dynamic/pairs.csv) 和 [steps.csv](../dynamic/steps.csv)、本轮导出的 CSV、details.json、第 21 题的判分超时凭据及第 28 题的接续凭据。无需 API、运行容器、原始轨迹、Node 或远程机器。该命令不启动模型，也不写入文件。它独立按 Token 单价重算请求费用，核对 850 个组题对、550 条新轨迹的排序与重试、缓存更新次数、判分计数、五个项目的选档对照及 45 组配对汇总。还会核对第 28 题的接续 ID、之前的账单与最终补丁摘要，按开局哈希独立匹配四种比较范围，重算移除中断题后的费用和通过数。对 [outcomes.csv](outcomes.csv) 还会重新计算每题的通过组、未通过组、缺判分组及与固定 Medium 完全相同的解题集合。它只能检查导出表之间的一致性。若要认证上游实际请求、补丁和官方判分，请用下面的原始记录审计。

### 在独立目录复核

在 `research/pro-v2-luna` 里用以下命令打包已提交的文件。解压到独立目录后，在包含 `cases.json` 的那一层运行上面的复算命令。这个文件集覆盖本轮报告、复算和本地适配源码。更早的 RouteFM 页面、100 题画像及其他归档链接需完整仓库。

~~~powershell
git -c core.autocrlf=false archive --format=zip --output=pro-v2-public.zip HEAD -- survey cases.json pins.json dynamic vsr experiments.html COMPARISON.md EXPERIMENT.md
~~~

已在没有 `local` 的 Git 导出目录验证。Git 的 LF 文件和转换成 Windows CRLF 的表格均得到 9,367 次请求、2,931 次本地分类、可核费用 $5.234510060 和 3 次费用未知。在三个独立副本中，给首条请求费用增加十亿分之一美元、改写原生 HTTP 选档、改写原生输入选档的测试都触发了错误。反例只改临时副本。题单仅接受完整 LF 或完整 CRLF 两种换行，其他编辑仍按原始摘要校验。

### 验证原始轨迹

PowerShell 使用 Python 3.12、NumPy、[Node 22.16.0](gh_native.md#冻结工作流的运行时) 和实验构建产物。以下命令不会调用付费 API 或更新工作流反馈。带 `--final` 的 005 命令需要 550 份生成记录、完整的判分或唯一经过核验的超时终态、所有工作节点的回放文件及历史账本。完整对照还需要 Go 1.27、Rust、原生构建目录与 [CodeWhale 的原始归档和 release 依赖](cw_native/CATALOG.md)。最终报告的 [Rust 分派检查](GATE.md) 在临时目录编译，单独执行可用 `python -B -m survey.cw_native.dispatch_replay`。在新环境按 [vLLM 说明](VLLM.md) 预先编译两份 Go 二进制。本次 Windows 构建物按 SHA-256 校验。首次准备自适应控制器时，按[控制器说明](gh_controller.md)执行 `python -B -m survey.gh_pipeline_build --fetch`，只下载上游锁定的五个依赖并离线校验。

~~~powershell
$env:AWF_ARCHIVE = "local/survey05/gh-native/awf.tar.gz"
python -B -m survey.gh_pipeline_build
python -B -m unittest survey.test_audit survey.test_submissions survey.test_verifier_timeout survey.test_metrics survey.test_cost_components survey.test_judge_time survey.test_paired_outcomes survey.test_cw survey.cw_native.test_native survey.test_stage survey.test_gh_routes survey.test_gh_native survey.test_gh_matrix survey.test_gh_defaults survey.test_gh_controller survey.test_gh_upstream survey.cw_native.test_catalog_contract survey.cw_native.test_dispatch_replay survey.test_native_paths survey.test_defer survey.test_safe_drain survey.test_redelivery survey.test_direct_input survey.test_decision_check survey.test_serial survey.test_restore_diff survey.test_recovery survey.test_readonly_timeout survey.test_lite_trace survey.test_lite_upstream survey.test_lite_sessions survey.test_lite_precedence survey.test_restore_edits survey.test_stage_replay survey.test_stage_session survey.test_order_replay survey.test_replicates survey.test_gh_levels survey.test_allocation survey.test_direct_contrast survey.test_native_turns survey.test_session_probe survey.test_jev_systemone survey.test_verify_export survey.test_continuation survey.test_openings survey.test_cache_turns survey.test_native_stream survey.test_gh_clock survey.test_gh_runtime survey.test_gh_impact survey.test_vela_extra survey.test_vllm_openings
python -B -m dynamic.audit --final
python -B -m survey.audit
python -B -m survey.audit --final
python -B -m survey.decision_check 1 --submissions
python -B -m survey.direct_input
python -B -m survey.direct_windows
python -B -m survey.direct_contrast
python -B -m survey.native_turns
python -B -m survey.cw_native.contract_requests
python -B -m survey.jev_systemone_replay
python -B -m survey.lite_trace
python -B -m survey.lite_precedence
python -B -m survey.stage_replay
# 另按 survey/stage_native/README.md 准备离线增量程序
python -B -m survey.stage_session_replay
python -B -m survey.order_replay
python -B -m survey.gh_levels
python -B -m survey.gh_clock
python -B -m survey.gh_controller
python -B -m survey.vllm_openings
python -B -m survey.openings
python -B -m survey.session_probe
python -B -m survey.stream_replay 0 1 2 4 workflow
# 上面的两个长度检查只量输入。未留存原生离线分数时，先在正式判别进程退出后按顺序执行下列命令。
if (-not (Test-Path local/survey05n/direct-contrast.json)) { python -B -m survey.direct_contrast --score }
if (-not (Test-Path local/survey05n/native-turns.json)) { python -B -m survey.native_turns --score }
python -B -m survey.lite_sessions
python -B -m survey.native_http
python -B -m survey.metrics --final
python -B -m survey.report --final
~~~

[Open-Jev 服务协议](SYSTEMONE.md)以原始 logits 验证 2,931 个判别请求，仅在隔离网络内启动原版服务。需要事先准备 [CodeWhale 的 Rust 依赖](cw_native/upstream_tests.md)。[CodeWhale 旧接口](cw_native/contract_wire.md)的核对单独保留。另用 `python -B -m survey.native_http --direct-only` 只检查原生 Switchyard 窗口。去掉参数会在原生输入打分、LiteLLM 会话复核结束后联测三种原版客户端，重建 [native_http.csv](native_http.csv)。两个命令都禁止调用新模型。

各项目的额外源码对照均与求解主循环隔离。运行时不能用 Python 的优化选项关闭断言。

| 范围 | 如何运行 | 经过的边界 |
| --- | --- | --- |
| [vLLM](VLLM.md) | `python -B -m survey.vllm_check` | 另行编译上游分类答案发布函数和数值谓词，核对 63 个历史开局、1 个新增开局、阈值和配方优先级。 |
| [Switchyard](stage_native/prefix_check.md) | `python -B survey/stage_native/prefix_check.py --projection-only`，以及 Linux 上的完整前缀命令 | 分开检查模型分类输入与 Stage 原版记忆、保持、覆盖、回退。 |
| [CodeWhale](cw_native/CATALOG.md) | `python -B -m unittest survey.cw_native.test_catalog_contract`，另见 [置信度检查](GATE.md) | 对照用户轮次、单候选、截断处理和 Rust 判别函数。汇总时输出 turns.csv，每题记录工具批次带来的额外分类开销。 |
| [LiteLLM](LITELLM.md) | `python -B -m survey.lite_boundary 1` | 在已部署机器上限制网络为环回地址，验证原生 Router 请求、别名、四级分类和格式重试。 |
| [gh-aw](gh_native.md) | `python -B -m unittest survey.test_gh_matrix` | 用原表遍历 240 个标签组合和候选子集，检查 JS 历史反馈。offers.csv 单列只提供 Luna 三档的查表结果。另用 `survey.test_gh_defaults` 验证原生无分类输入及同模型三档的探索限制。[串联控制器](gh_controller.md)再执行 6 种配置各 50 次，核对查表、候选准入和回复回执。没有新增解题成绩。 |

[历史两组的 Go 测试](vllm_session_tests.md)与[实测参数对照](session_native/README.md)分别核验上游默认行为和实测适配。`python -I -B survey/vllm_session_tests.py` 在本机执行原版单测，`python -B -m survey.session_probe` 复核 1,516 个历史步骤。

[上游 Go 测试](go_upstream.md)从锁定源码核对 vLLM 与 gh-aw 配方。gh-aw 另有[原版 Node 测试](gh_upstream.md)，覆盖控制器和历史反馈。CodeWhale 的[原版 Rust 测试](cw_native/upstream_tests.md)与自己的适配测试分开计数。

[LiteLLM 原版单元测试](LITELLM.md) 可用 `python -B -m survey.lite_upstream 4` 在部署的工作机复核。增加 `--locked-http` 切换到上游锁定的 HTTPX。首次准备测试依赖需要 `--fetch`。

离线用例被跳过时不计为通过。网页复核需配置好 Node 的 Playwright 和 Chrome，运行 `node survey/web_test.cjs --final`。组件测试可在全量完成前去掉报告和网页测试两处的 `--final`，此时产物仅写入本机预览目录。

[审计模块](audit.py) 将每条正式决策与原生模型的尝试记录、网关日志、线上发送记录和原始用量逐条连接。按会话复原已提交的档位、配置更新顺序和缓存键。格式错误不会消耗新的路由机会。输出截断等未完成响应计费，已提交历史保持上次完整状态。对照官方测试清单、首判日志、补丁哈希和 reward。独立分类费用不计入执行器自己的 `estimated_nano`，会完整加回实验总额。未传 `--final` 时只核对不同主机快照中都已可见的完整记录，不能据此确认全套完成。

[生成记录读取器](submissions.py) 在本轮所有决策回放中只打开生成端文件。它根据原始题单定位任务，验证实验目录、组名、会话、尝试 ID 和归属，不需要判分目录。六组历史对照在核验首条消息时读取其已归档记录。正式汇总时分别核对生成记录、回放摘要和判分回执，缺项不得补零。

[回放模块](replay.py) 在原始节点依次读取 `traj.json` 每个请求之前的可见前缀，包括官方以用户角色保留的 FormatError。重跑原生决策逻辑，替换所有在线判别器传输，复用当次已经保存的 Open-Jev 输出，不重复计费。清单后端只保留分类结果和文本哈希，因此可以复建输入、验证已解码标签及回执，不能用哈希还原原始生成文本。Open-Jev 的 logits、温度、概率和选择分别复核。自适应策略从空历史用上游 JS 再算全部 50 次选择，且后一个请求必须晚于前一次反馈。

[Switchyard 原始输入](direct_input.py) 的 `direct(messages, choose)` 将上游结构化输入和整道问题原封不动交给 `choose(state, questions)`。回调应返回包含 `answers.route.choice` 的答复。9 个合成前缀已在 1 号机调用原生 libsy 并在 3 号机通过 Open-Jev 的 compile_request 和 format_response，使用模拟分数，不代表判别准确率。执行 `python -B -m survey.direct_input` 读取已完成的真实前缀，验证当时的摘要和问题哈希，返回长度、哈希和省略条数。判别输出只用于关闭离线 Rust 通道。受限于实验服务的 12,000 字符 JSON 状态和小于 20,000 字节请求体，当前正式组继续使用统一摘要。界限属于本研究的服务配置。

[判别器离线校验](decision_check.py) 在第一台指定执行机调用上游选择器，在 3 号机使用原 Open-Jev 的题型编译、温度和 format_response。只传递已保存的分数、哈希和选档字段。用不含真实任务的占位状态检查问题形式，直接读取原始 logits，验证概率、置信度、答案和选档是否逐项相同。没有二次执行神经网络前向推理。完整报告要求每条正式本地判别都有 [对应凭据](decision_check.csv)。若只是预览，另列已完成校验的数量。

[原生输入配对](direct_contrast.py) 复用 DirectClassifier 的 input 与 questions。已有 direct-contrast.json 和 direct-windows.json 时，运行 `python -B -m survey.jev_window` 可用原版 Jev 编码器在断网进程内单独检查传输前的长度限制。默认只用冻结的分词器测量每个选项，检查包括聊天模板在内的最长候选。需要重新判别时先执行 `python -B -m survey.fleet snapshot` 和 `python -B -m survey.decision_check 1 --submissions`。后者要求 550 条轨迹已生成，主请求、分类请求、判别记录和计费回执逐条对应，不需要读取未完成的判分。确认已结束正式调用，再关闭本轮的在线 judge.py。独立的判分容器可继续运行，正式成绩仍由最终审计复核。运行 `python -B -m survey.direct_contrast --score`。重放进程发现正式判别器仍在运行会直接退出。离线重新加载相同权重、INT8 算子、模型头和温度，指纹不符即停止。每台执行机各取一个开局摘要验证原来分数，再处理所有能完整放入 4096 Token 的原版结构化输入。两条 `--score` 入口先核对 550 个生成会话、全部本地判别凭据、预期请求集合和对照输入，完整回传后再核对一次，核验通过后才会原子替换离线结果。Direct 和 Stage 先对齐所有请求，包括不调用判别器的格式重试。超限只报数量，不通过截断或摘要替代。最后将可用选择传回原执行机，逐一交给 Rust 选择器核对。

结构化状态仅通过实验主机之间的 SSH 通道在内存传输，不写入报告。3 号机离线分数单独存放在 structured-prefix-v1，按请求 ID、内容和问题摘要核验，不进入正式 scores 目录、费用账本或工作流。完整回放生成 [direct_contrast.csv](direct_contrast.csv)，记录模型限制与在线 HTTP 限制、原生概率和实际档位之差。只回答输入形式是否改变选择，不产生新答案或新通过率。

[首条用户消息与原生预路由](native_turns.py) 检查另外两种输入路径。用 `python -B -m survey.native_turns --probe 1` 可在已有部分轨迹时检查 1 号节点的取数、分词和传回路径。探针借用存档答案，只检查调用协议，不作为原生分数，也不写入结果。完整判分后，等 DirectClassifier 的本地推理退出，再执行 `python -B -m survey.native_turns --score`。两者共用排他锁，第二批使用独立的 user-inputs-v1 离线目录。

每次加载前重算 [原生输入复测所用的本地模型指纹](jev_assets.json)。基础模型与分词器取本地冻结版本，跳过 README 与 LICENSE，各文件用相对路径、字节数及 SHA-256 生成有序清单，并把 150 份 INT8 矩阵及其清单单独归档为一组摘要。这是对离线推理开始前的文件做的核对。正式服务启动时的版本清单见 [versions.json](versions.json)。两份清单分别保留。

每次重新加载都要重新计算四个或八个摘要正对照。只有模型文件、运行库、请求 ID、输入、问题、策略与响应摘要均吻合时，才复用已完成的原生输入打分。发生中断时保留原生打分，后续重跑同一条命令。旧进程仍占锁时最多等 90 秒，超过后退出，不中断之前的任务。采集和回传各限定 900 秒，单批本地模型复测限定 6 小时。

- CodeWhale 的 dual 和 saving 每题核对首条用户消息与两问内容一致。把未做实验摘要的消息原样交给 Rust，保留其 4,000 字符截断和省略号。对输入只推理一次，再由原选择器分别应用两组设置，报告截断数、采纳、拦截和所选档位。未模拟用户在整段工具循环中再次发言。
- LiteLLM 的 complexity 逐次将当时的消息列表交给原生 `async_pre_routing_hook`。无网络的传输替身只采集 Jev 收到的状态与问题。逐题保存状态哈希序列，单独计数格式重试和绕开分类器的请求。只在输入与本题开局完全相同时复用原生开局的新分数，再交给同一钩子，按请求 ID 对比正式档位。
- 每台执行机、每种输入都先核验一个摘要的原始打分，校验八个对照和 100 份独立开局。生成 [native_inputs.csv](native_inputs.csv) 的 150 行，包含两组共享的 50 份 CodeWhale 判别。不会据此重算通过率、正式费用或计入新的 API 请求。

## 2 · 上游构建

| 项目 | 实际入口 | 部署要求 |
|---|---|---|
| [vLLM Semantic Router](https://github.com/vllm-project/semantic-router/tree/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3) | [build_mom.py](build_mom.py) 和 [mom_main.go](mom_main.go) | 取对应 GitHub 源码归档到 `local/vsr/vsr.tgz`。使用 Go 1.27.5 运行 `python -B -m survey.build_mom --extract`。校验归档及 DSL，编译原 Go 投影函数、DSL 与决策引擎。Vela 首轮输入严格匹配 [signals.csv](../vsr/signals.csv) 的 SHA-256，缺失即停。 |
| [Switchyard](stage_native/README.md) | libsy 原版 StageRouter 和直接分类 | 按链接用 Rust 1.96.1 和 musl 构建，运行自检。去符号后的 Linux 产物放在 `local/survey05/stage05`。 |
| [CodeWhale](cw_native/README.md) | 上游两问、阈值、清单、解析器 | 运行 `python -B survey/cw_native/prepare.py`。Windows 原生构建用于单测，静态 Linux 产物为 `local/survey05/cw-native-linux`。未复制客户端的鉴权、持久化和工具循环。 |
| [LiteLLM](https://github.com/BerriAI/litellm/tree/v1.113.2/litellm/router_strategy/complexity_router) | [native_adapters.py](native_adapters.py)、[routing.py](routing.py) | 复用执行环境中的 1.113.2。注册三个模型别名。复杂度路由用原版 Jev 客户端接口连接冻结服务，旧 Session Policy 使用实验 004 的 Go 程序和先验。 |
| [gh-aw 和 AWF](gh_native.md) | `gh_native.table`、`gh_native.adaptive` | 运行 `python -B -m survey.gh_build --fetch`。选择器部署和离线证据复核都使用 Node 22.16.0。正式调用时仅控制端运行 JS。 |
| [Open-Jev](https://huggingface.co/ZefanCai/Open-Jev-2B) | [judge.py](judge.py) | llm-router-3 的既有 Open-Jev 冻结环境，2B 权重、INT8 加速、官方 compile_request 和 format_response。校验 `versions.json` 中温度、模型头、分数及接口摘要。不读取判分、补丁或其他组的结果。 |

源代码的固定版本、独立适配边界和各自验收用例见链接。原先的 [stage.py](stage.py)、[cw.py](cw.py)、[gh_routes.py](gh_routes.py) 仅作离线差异对照。正式启动使用部署后的 `cw.py`，该文件来自 `cw_native/__init__.py`，内容哈希已冻结。任何上游库或工具不可用都会阻止对应正式调用。

## 3 · 复现实验前的检查

- 使用同一任务顺序、Docker manifest、`mini.yaml`、mini-SWE-agent 2.4.6 和 `worker_compare.py`。执行器与网关文件位于各主机的 `/root/workspace/pro-v2-luna50-r1`，正式运行子目录取自 [plan.py](plan.py)。主机 0 为 deepswe，1 至 4 分别对应 llm-router-1 至 llm-router-4。3 号只运行判别器。0 号同时运行 API 网关和反馈序列器。
- 复跑需先在独立检出中设置新的 RUN 和独立日志、缓存、端口、会话名。复用旧目录可能导致重复计费或历史污染。原始部署清单用于核验本轮数据，重新构建或更改参数必须另存清单，不允许覆写本轮清单以绕过核验。
- 模型凭据只由原网关在 0 号读取。执行节点通过 SSH 环回转发访问 28707，0 号访问本地 28706。每个工作进程的原生模型走本机 28708 中继。判别器为 28709。先确认没有同端口服务。不要暴露公网监听。
- 常驻转发在单独终端运行 `python -B -m survey.fleet tunnel`。本次 `survey05n` 沿用试接入已建立的同端口 SSH 通道，监管进程的停止标记在 `local/survey05/stop`。这不会共享请求会话或路由状态。新一轮监管进程读取其自己的 `local/<RUN>/stop`。
- 只在空的运行目录执行下列准备命令。检查原生工具摘要、每台执行机的 11 条 SMOKE OK、网关的 GATEWAY MOCK OK、判别器 READY 和 link 的健康响应。模拟的模型调用不收费。拉镜像和冻结判别器预热需要网络、磁盘及 CPU。

~~~powershell
python -B -m survey.fleet prepare
python -B -m survey.fleet native
python -B -m survey.fleet deploy
python -B -m survey.fleet judge 3
python -B -m survey.fleet check 0
python -B -m survey.fleet gateway 0
python -B -m survey.fleet link
python -B -m survey.fleet status
~~~

## 4 · 真实运行和回收

**以下 start 会产生费用。** 通过上述检查后，在每台执行机对应的新运行目录创建空文件 `full`，然后运行 `python -B -m survey.fleet start`。不创建 full 时只跑首题的 MoM 和 Stage，同时等待放行。只传一个主机编号可单独启动该节点。正式 005 直接启用 full，试接入四份另行登记。

任务按镜像分组，每题 11 个隔离工作区。一般每节点最多两路生成，其中至多一路 Open-Jev。0 号最多一路判分，其余最多两路。下标 47 的任务生成和判分均限制并发。只释放本实验持有、摘要匹配且没有运行容器引用的镜像。adaptive 全集群仅一个未完成的选择，收到官方结果并核对账单后提交一次反馈，其他组不等待这一反馈。

~~~powershell
python -B -m survey.fleet status
python -B -m survey.fleet snapshot
python -B -m survey.replay
python -B -m survey.openings
python -B -m survey.session_probe
python -B -m survey.audit --final
python -B -m survey.direct_input
python -B -m survey.decision_check 1 --submissions
python -B -m survey.direct_windows
python -B -m survey.cw_native.contract_requests --fetch
python -B -m survey.jev_systemone_replay
python -B -m survey.lite_trace
python -B -m survey.lite_precedence
python -B -m survey.stage_replay
python -B -m survey.stage_session_replay
python -B -m survey.openings
python -B -m survey.session_probe
python -B -m survey.order_replay
python -B -m survey.gh_levels
python -B -m survey.gh_clock
python -B -m survey.stream_replay 0 1 2 4 workflow
# 确认 550 份生成记录及原始判别均通过核验，按上文说明关闭本批次的 judge.py
python -B -m survey.direct_contrast --score
python -B -m survey.native_turns --score
python -B -m survey.lite_sessions
python -B -m survey.native_http
python -B -m survey.report --final
~~~

原始快照保存在 `local/<RUN>`。不经 Git 传输题目全文、模型原文、凭据、容器输出或补丁。确认各节点均已结束、核验判分或经审核的终止记录、审计和回放通过后，按 pid、工作目录和命令身份核实，仅关闭本批次专用进程与 SSH 转发，原始证据保留。

### 复核原始与常驻程序的调用

每台执行节点完成 `survey.replay` 后，可在本地分别运行 `python -B -m survey.stream_replay 0`，其余节点换用 1、2、4。所有工作流已确认后再运行 `python -B -m survey.stream_replay workflow`。两份回放都屏蔽外部请求，结果只存本地，原始轨迹不变。详见[进程复用与限制](STREAMS.md)。

### 核对 17 组的实际开局

在全部判分后执行一次 `python -B -m survey.openings`。该程序以只读方式检查五台机器上三批正式运行的原始轨迹，生成本机私有的 `opening-contract.json`。最终汇总会将记录绑定到同一题、首个主请求、镜像和实际版本。新组还会核对会话与原生回放的整条轨迹摘要。审核 P2 系统与任务模板、格式错误和观察模板、最大连续格式错误数、DefaultAgent 类与版本、步数、费用、时限、输出上限、Docker 类型、CPU、内存等。固定 High 允许显式 High，其余执行器禁止遗留的默认档位。只导出非敏感摘要与标识。

[逐题开局](openings.csv) 中 opening_sha256 直接取实际首条用户消息。normalized_sha256 仅用于诊断，严格限于替换题面外一条精确匹配的内核版本行，任何其他差异都会阻止报告发布。全部 11 个新组对同题的开局必须逐字节相同。历史组的运行主机不同，不能仅凭相同模板就假定字节相同。

[严格配对](matched.csv) 保留费用完整且未中断的题，另按实际开局哈希对齐。medium 和 session 分别要求新组与单个历史基线相同，primary 同时要求两条主要基线都相同，all 则要求 17 组都相同。各范围内只比较同一批题，indices 给出从 0 开始的实际题号。题目筛选不读成绩或费用。历史自适应的反馈顺序不回滚。sensitivity.csv 中 common 只剔除了第 40 题临时更换 Vela 开局的影响，不能代表所有历史组间版本一致。

### 看换档后的缓存读取

[逐请求记录](steps.csv) 的 cache_turn 将开局、格式重试、没有回执、网关已过期、上一步未完成的情况单列。其余工具轮比较同一会话中相邻主请求，核对上次提交档位和 configuration_update 数量。previous_prompt 是上一主请求的全部输入，cache_gap 等于该数减去本次 hit，保留正负号。清单分类不插入主请求序列。分组和累计值见 [cache_turns.csv](cache_turns.csv)，gap_counts 以 `差值=出现次数` 表示。previous_no_cache 表示前一次用量完全没有缓存读和写。读数来自用量回执，无法确认服务端缓存位于哪台机器或某个 Token 的来源。不能把总输入减缓存读当成换档损失。公开脚本会从逐请求表独立复算。

[同轨迹比较](cache_within.csv) 只包含上一主请求有缓存读或写，而且同一组同一道题内同时出现保持和换档的轨迹。每行分别给出换档和保持时的次数、差值范围与总和、读取及输入总量。`summary.csv` 中 `main_hit_pct` 只算主请求，`hit_pct` 另外包含 CodeWhale 清单分类。没有用量的主请求不参与这两个比值，相关分类调用有回执时仍计入总量。

### 核对缺少用量的请求

[逐步记录](steps.csv) 用 unpriced 标明未收到用量的主请求，known_usd 只计能核对的部分。汇总、逐题与配对 CSV 的 cost_basis 为 complete 或 known_subtotal。前者有完整计量，后者是费用下限。配对表的 reference_nano 与 known_nano 均只取同题交集，参照必须有完整用量。若已知部分较省，missing_to_parity_usd 给出还差多少美元就与参照持平。该列留空代表已完整计价或已知小计已达参照价格。节省率的抽样区间不会估计缺失金额。在可确认的低价排名与达标数中只采用有完整账目的组，所有判分照常保留。

## 5 · 未开题的整组迁移

4 号机的内存不足以同时运行多个 ProtonMail 容器，改用单槽后，它将成为最长的队列。按 [事先约定](PLAN.md)，尾部尚未开始的 39 号交给 0 号机，32 和 34 号交给 2 号机。此处及 CSV 中索引从 0 开始。每题全部 11 组一起移动。第一次迁移后的题数为 13、20、11、6。3 号机继续服务冻结的 Open-Jev。

第一次迁移使用 [allocation.py](allocation.py) 的 `--move`。4 号机先用 pause 排空已提交的工作，等生成、判分和反馈都完成后用 stop 退出原调度器，网关和 SSH 通道保持运行。在工作目录执行 `python -B -m survey.allocation --move 4` 取得排他锁并确认三道题没有工作目录、调用日志、工作流租约或反馈，随后仅更新队列，原始队列和调度日志前缀摘要另存。恢复 4 号机单槽调度。接收节点须先到达 COMPLETE，确认原队列每一组都已判分且历史反馈已确认，才能执行 `python -B -m survey.allocation --move 0` 或 `--move 2` 并恢复该机已有的 run05.py。接收回执引用同一份释放凭据。调度先后可能影响 adaptive 的到达顺序，实际历史见 workflow.csv。

另一次迁移源于 1 号机磁盘增长。两次完整预拉与 Go 判分并行时，最少剩余空间分别约 0.82 GB 和 0.95 GB。只释放了各次由本实验拉取、经摘要核对且没有任何容器使用的下一题镜像。尾部第 30、20 号尚未启动，整题划给有余量的 2 号机。两机内核均为 5.15.0-204-generic。这次变更后的 0、1、2、4 号机依次负责 13、18、13、6 道题。

第二次使用 `--tail 1` 和 `--tail 2`。在 1 号机已停、27 号题全部生成、已启动的判分有结果后，确认两道尾题均未启动，记录独立的队列释放凭据。转交给 2 号机前，核对 27 号的历史反馈已确认，2 号机原有 121 份已判分，且第一次交接凭据和日志前缀仍然匹配。两次交接独立记录，不能覆盖对方的摘要。

正式汇总会检查两次共五个迁移回执、日志前缀、逐题归属和 50 题唯一覆盖，输出 allocation.csv。过程中只有已经接收的节点可出现对应轨迹。未使用迁移的独立新实验仍按原题单核验。上述动作不改冻结的 plan.py、run05.py、镜像、资源上限、判分或策略。

39 号题第一次预检时发现内核信息改变。另将本题原版用户消息以原始 UTF-8 字节保存至本机非公开缓存 local/survey05n/vela-39.opening。只读复核可直接使用 [vela39.json](vela39.json)，若需重新计算，请在实验 003 的离线 Vela 环境中运行 `python -B -m survey.vela_opening`，结果另存至同一缓存目录，不覆盖已冻结的信号。本轮 0 号机使用 [vela_extra.py](vela_extra.py) 补齐三个取信号的入口。其余节点沿用原始 63 条记录。更多细节见[处置记录](INCIDENT.md)。

### 判分上限和缺失反馈

主表 `solved` 使用相同时限下的解出数。未等到判分的提交在此项记为限时内未解决，逐题表的 `official_solved`、`passed`、`required` 和 `verify_s` 留空。用 `verification` 区分官方判分、历史对照和判分超时。汇总表的 `graded` 为有正式结果的样本数，`solved_upper` 为把所有未知结果均看作通过的上界。配对胜负和区间都使用限时口径。汇总表 `verify_s_known` 仅合计正式判分的用时，有超时时整组 `verify_s` 留空。历史组没有导出的判分时长。生成费用仍逐请求核对。

[终态核验器](verifier_deadline.py) 仅允许已经核查过的特定提交，核对容器命令、前后日志、运行时限、执行文件、工作流租约、题号、补丁和所有请求。没有终态凭据的缺失仍会阻止汇总。没有官方判分时不生成 reward，工作流末行 `feedback_received=0`，不伪造反馈，也不续跑调度。公开复核另行检查末次选档的角色、原因、历史摘要和候选切换记录。

## 6 · 中断处理

**先写 `pause` 暂停新生成。** 在执行节点运行目录等待所有现有生成、请求、判分和已发起的反馈完成，核对没有未闭合的尝试。确认工作进程退出或空闲，再用 `stop` 退出调度器。`stop` 也会关闭 `channel.py`，提前写入会中断在途执行。严禁把 `stop` 用作暂停标记。后续实验可单独构建[等待在途任务完成的版本](DRAIN.md)。它不改变本轮已冻结的文件。

第 28 题的两次连接拒绝发生在本地转发阶段。原始记录、接续位置和摘要见[接续证据](continuation27.json)。[核验模块](continuation.py) 已集成到 `survey.audit`，复核时只运行审计命令。该次接续已完成，不要重新运行接续、安装或重发命令。

不要重启仍有请求的网关。网络传输重试保持同一请求 ID。已提交的补丁继续判分，不为获得更好的结果重复采样。存在部分轨迹、判分日志或无用量错误时先核对记录。无法确认的用量单列，不能记成免费。本次第 18、19、33 题的[中断处置和补丁核验](INCIDENT.md)记录了四组执行或判分超时，以及两次 HTTP 500 和一次 504。第 33 题自适应组和节费组分别只有四次、两次只读操作，各自用空补丁判分，[只读证据](readonly_timeout.py)绑定原始请求和镜像。完整 50 题和移除四道中断题的 46 题对比均保留实际反馈顺序。再移除首轮系统版本有差异的第 40 题，余下 45 题。4 号机恢复后和 0 号机最后一题的后七组只用一个执行槽，保留原容器资源限制和时限。运行中的其他机器曾用 [defer.py](defer.py) 提前处理下一题不依赖历史反馈的组。恢复工具只适用于这一次特定的轨迹和镜像，不能在已有判分的目录再次执行。

[结果构建器](metrics.py) 对 50 题按题号配对，在同一轮抽样中重抽两组，按总费用比计算节省幅度，种子 20261219，共 20,000 次，取 2.5% 和 97.5% 分位数。正式表保留主模型与路由请求、缓存、推理、费用及逐题差异。未传 `--final` 的预览只写入独立的 `local/<RUN>/preview`，不会覆盖正式结果。

### 费用构成与判别等待

[每题账单](cost_components.csv) 中每个数额以十亿分之一美元计。普通输入先扣除缓存读和写入，长写是写入的一部分。输出先扣除推理，剩余部分含工具调用。主请求和有单独账单的清单分类请求按各自回执加总。每一列都能由 [pairs.csv](pairs.csv) 复算，各项相加必须严格等于可核实金额。缺少用量的主请求没有估算为零。

[判别计时](judge_time.csv) 只统计有本地 Open-Jev 回执的请求。时间单位是微秒。opening 是开局，hold 和 switch 分别是工具返回后保持原档和换档。all 表示四组合计。total_us 取执行机包围整次决策的单调时钟。compute_us 取判别服务编译输入、前向计算和整理输出的用时，queue_us 是请求等待互斥锁及已有结果检查的时间。other_us 是前者与后两项之和的差值，不能全部归因于网络。分类后仍用原档的请求也消耗了判别时间。这里只拆分已发生的耗时，未假设去掉某次分类后其他请求的排队时间保持不变。

### 从概率核对档位

公开复算器分别从 `steps.csv` 的历史判别答案和 `systemone.csv` 的官方协议答案核对候选集合、最大概率项、归一化置信度及档位。对 `native_inputs.csv` 和 `direct_contrast.csv` 另核对原生输入的档位、差异方向、配对来源、对照数量和统计汇总。真实模型的原始分数和完整输入留在私有归档。公开表可以检查内部一致性，不能证明模型权重、判分器或时钟的真实性。
