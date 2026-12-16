# Pro V2 单模型路由回放

主实验沿用 [题目](../cases.json)、[镜像摘要](../pins.json) 与 [首判口径](../COMPARISON.md)。所有命令在本目录执行。仅做离线回放，不调用主模型、启动 Docker 或重新判分。

## 直接复核

```powershell
python -B test_rules.py
python -B verify.py
```

只需 Python 3.12 标准库。校验每题每档的路径、首轮分数与优先级、档位匹配、通过数、请求数、Token 和按分项单价重算的费用。CSV 不含题面或工具内容。该步骤直接使用留存的语义信号和首次判分，不重新推理 Vela，也不重复验证原始回执。

- [signals.csv](signals.csv) 每行是一个不同的首轮用户输入。同一题不同服务器的系统信息可能产生两行。arms 列列出共享此输入的固定档。seconds 是本地或节点 CPU 的本次推理时间，包含不同硬件和冷启动影响。
- [replay.csv](replay.csv) 每题一行。U 表示题面，T 表示以工具结果结束的请求，R 表示工具结果后执行器发送的格式修复消息。每个字符对应一次主模型请求，多个一起返回的工具结果只占一个字符。费用字段 nano 的单位为十亿分之一美元。输出含推理，输入含缓存读写。
- ladder、session 和 mom 为完整匹配的历史档位。unmatched 表示不具备整题路径，禁止借用其他档的结局。shadow_up 是额外调用 Go 核心打分的建议次数，不计入实际切换。

## 从原始记录重建

需要原先实验的本地 local 目录及服务器端被冻结的轨迹。先用 [compare.py](../compare.py) 核对四档首判数据。[collect.py](collect.py) 只读访问原节点，只导出首轮用户消息、请求 ID、角色、格式错误、上一批工具数及非零退出数量。涉及题面和内核信息的临时文件存入忽略目录。重跑前确保使用原实验节点，不要给新集群套用旧主机名。

```powershell
python -B collect.py
```

准备 vLLM Semantic Router 的 [85ec9a31](https://github.com/vllm-project/semantic-router/tree/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3) 源码。把该版的 `src/semantic-router/pkg/sessionpolicy` 与 `config/recipes/built-in/latest/mom-v1/recipe.dsl` 放在下列路径。recipe.dsl 保持原始 LF 换行，勿使用本地旧版替代。Go 1.27.5 构建时不需要依赖下载。

```powershell
$dir = (Resolve-Path ../local/vsr).Path
$pkg = "$dir/src/semantic-router/pkg/sessionpolicy"
New-Item -ItemType Directory -Force "$dir/probe/sessionpolicy" | Out-Null
Get-ChildItem "$pkg/*.go" | Where-Object { $_.Name -notlike '*_test.go' } | Copy-Item -Destination "$dir/probe/sessionpolicy"
Copy-Item session.go "$dir/probe/session.go"
Push-Location "$dir/probe"
if (!(Test-Path go.mod)) { go mod init probe }
go build -o ../probe.exe .
Pop-Location
python -B check_gates.py
python -B replay.py --rules-only
```

Linux 下将构建产物命名为 probe。[check_gates.py](check_gates.py) 使用原版 src/semantic-router/pkg 下的 classification/classifier_signal_conversation.go、extproc/req_filter_classification.go 和 extproc/router_learning_retention_move.go，单独编译两个判断函数并检查移动限制。全量复现时请保留这三个文件。Go 探针使用同一 Luna 的 Low 与相邻 Medium，候选档位单价相同。每题新建 Memory，先评分后记入当次使用量。开局 Unscored，随后累计观察并额外调用 Decide 生成诊断分数。探针使用 1 秒的合成间隔、默认 medium 难度和默认先验，工具非零退出作为诊断证据，未识别测试结果。当前模型不变时，两动作的前缀与延迟项相同，这项诊断不能衡量实际缓存损失。

## 重新推理首轮信号

将 [Vela 2.0 0.8B](https://huggingface.co/vllm-sr/Vela-2.0-0.8B/tree/a778eb2ae2304cfa72fca7e53a19136dea5be012) 的 SHA256SUMS、所有 JSON、safetensors 及 Python 文件下载到 `../local/vsr/a778eb2ae2304cfa72fca7e53a19136dea5be012/`。把上述配置放入 `../local/vsr/recipe.dsl`。脚本在导入模型代码之前核对清单、源码、权重与配置摘要。另建 Python 环境安装 CPU 依赖。

```powershell
python -m pip install torch==2.8.0 transformers==5.17.0 "numpy<2.4" pyyaml
python -B vela.py
python -B replay.py
python -B verify.py
```

[vela.py](vela.py) 按输入摘要缓存结果，续跑会跳过已有的 inference/*.json。独立复现请使用空的 inference 目录。建议使用独立副本以免覆盖已归档的 CSV。全量回放还会核对历史网关请求和首判结果。首轮由原始用户消息判断，在后续工具循环中先由优先级确定 High，跳过无关的语义推理。这个优化只适用于本批纯文本、低于 200K、单次用户指令的轨迹。

## 适配范围

- [阶梯动作](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/extproc/router_learning_retention_move.go#L177-L201) 在没有持有档位时没有可执行动作。活跃工具循环会阻止方向性移动。本次采用 Low 起步、延续时保持、真实用户纠错时升档这一映射。额外测试每个续步都请求升级，核实限制本身的影响。
- [会话记忆](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/extproc/session_routing_memory.go#L92-L103) 在工具轮记录结果。[应用逻辑](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/extproc/session_policy_apply.go#L9-L56) 依赖新指令与持有档位。按本实验的约定，自动格式重试属于原指令。未模拟任意 vLLM 部署对合成 user 消息的分类。
- [Balance 优先级](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/config/recipes/built-in/latest/mom-v1/recipe.dsl#L116-L249) 与 [工具循环定义](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/classification/classifier_signal_conversation.go#L285-L292) 由 [rules.py](rules.py) 复现。保留六个 SystemOne 问题名称、顺序、判据和赋权，保留 bash 工具，未强制 required。采用单模型映射，off 对应 none，max 和 xhigh 并入 high。未运行 Envoy、跨模型选择和各通道的默认输出上限。
- [Pro worker](../worker.py) 仍使用原固定档位逻辑。[Step06 bridge](../../../studies/step06/bridge/api.py) 可用 external_step 对接三档决策，但 Pro V2 还需请求级适配。若产生一条新路径，要在相同会话中从分叉处继续生成并走 Pro 判分，不能拼接两条基线。
