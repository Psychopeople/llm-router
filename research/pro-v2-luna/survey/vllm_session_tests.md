# 实验 004 的 Effort Ladder 与 Session Policy 上游单测

在 `research/pro-v2-luna` 运行 `python -I -B survey/vllm_session_tests.py --verbose`。去掉 `--verbose` 只打印分包结果、回放摘要和默认参数。Python 3.10+，Go 1.27，默认用 `local/vsr/go/bin`，可用 `--go` 指定工具链。

## 原版测试与边界

冻结版本为 [vllm-project/semantic-router 85ec9a31](https://github.com/vllm-project/semantic-router/tree/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg)。脚本先核对 `local/vsr/vsr.tgz` 的 SHA-256，再按实验 004 的文件清单拼接归档中的原始源码，核对 [dynamic/build.py](../dynamic/build.py) 固定的摘要。脚本只调用 Go 测试和默认参数读取程序，不启动模型、服务或容器。

| 上游包 | 顶层测试 | 子测试 | 核对内容 |
|---|---:|---:|---|
| [sessionpolicy](https://github.com/vllm-project/semantic-router/tree/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/sessionpolicy) | 25 | 4 | 全部原文件。效用比较、工具失败与中断、负反馈置信度、降档条件、换模型滞回、收益门槛、记忆、先验和故障恢复 |
| [extproc](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/extproc/effort_ladder_moves_test.go) | 11 | 0 | 相邻阶梯、同模型优先、候选故障转移、顶端越界、服务商支持的档位与客户端档位限制。另测模式、先验、记忆和新任务门槛的配置校验 |
| config | 6 | 19 | 保持与移动配置约束、默认任务类型、思考强度策略默认值和协议往返 |
| dsl | 7 | 9 | 阶梯、保持与入口思考策略的编译和反向转换 |
| selection | 1 | 0 | 档位影响候选身份，阶梯序号不影响身份 |
| classification | 20 | 80 | 工具结果、测试摘要、工具循环、会话状态和中英文线索，包含配套会话特征测试 |

本机 Windows amd64、Go 1.27.5 在两个独立临时目录复跑，每次 **70 个顶层测试和 112 个子测试通过，零跳过**。上游会话记忆样例回放了 40 个会话、967 条指令、23,378 次更新，最大编码长度 4,096 字节。回放检查记忆边界和编解码，不能用来估算修题通过率或路由延迟。

## 上游默认值与实际实验

脚本通过独立的 Go 程序读取 `EffectiveSessionPolicy()`、`DefaultParams()` 和 `DefaultPriors()`，不计入测试数量。

| 参数 | [上游策略](https://github.com/vllm-project/semantic-router/blob/85ec9a31b215bb3ea6e8da07e2217dede44d8ad3/src/semantic-router/pkg/sessionpolicy/policy.go) | [实验 004](../dynamic/router.go) |
|---|---|---|
| 生效方式 | 默认关闭，显式启用但不指定模式时只观察 | 每批工具结果后调用 `Memory.Decide`，由本地执行器应用结果 |
| 一次解决的价值、换档最低收益 | `$1`、`$0.02` | `$0.005`、`$0.0001` |
| 每请求新增输入、输出 | 1,500、600 Token，默认每条指令预计 3 次请求 | 0 个新增输入、1 个虚拟输出单位，单价取画像中一次完整请求的均价。保留每条指令 3 次请求的估算 |
| 中等难度的成功率先验 | `placeholder@0` 的 0.75、0.88、0.93 | 用独立 100 题的三档通过率覆盖，复杂度固定为 medium |
| 降档与保持 | 当前任务需明确提速信号才允许降档，换模型还有最短驻留和四条指令内次数限制 | 可信测试通过后把 `PaceFaster` 作为提速信号，开放下降一级。Ladder 的工具失败触发规则由本地定义 |

同一 Luna 改档时，原始效用函数将缓存重写成本、跨模型切换成本和短期回切惩罚计为零，最短驻留、四条指令内最多两次切换也只约束模型身份变化。当前模型本身的冷缓存预填充延迟仍会计入。是否实际命中缓存需要看上游用量回执。效用差门槛作用于普通选档，显式提速时优先服从提速信号。

## 复现条件

- 复用 [go_upstream.py](go_upstream.py) 的隔离环境。每轮新建临时目录，复制 `local/survey05/vllm-deps/pkg/mod/cache/download` 和 `local/survey05/vllm-session-deps` 两份只读输入。后者是按原 `go.mod` 锁定的 `github.com/stretchr/testify`、`github.com/davecgh/go-spew` 和 `github.com/pmezard/go-difflib` 的 Go 归档缓存。首次备料时仅下载这三个公开依赖，各自包和 go.mod 的 h1 已核对原 `go.sum`。
- 如需在新机器备料，使用归档中 `src/semantic-router/go.mod` 与 `go.sum` 在独立模块缓存中执行 `go mod download github.com/stretchr/testify github.com/davecgh/go-spew github.com/pmezard/go-difflib`，将该缓存的 `cache/download/` 内容放入上述第二个目录。
- 测试时禁用模块下载、VCS 和工具链切换，不读取自定义回放 CSV，使用 `go test -mod=readonly -count=1`。缺少依赖、失败、跳过或数量变化都会报错。
- 57 个顶层测试直接使用完整文件，另 13 个从混合文件按声明抽取并核对原文。测试函数体、断言库和被测算法均使用原文。五个直接测试阶梯的用例只需要路由器配置，因此辅助构造器只执行原 `config.ParseYAMLBytes` 并保留 `OpenAIRouter.Config`，省去未使用的分类器与会话服务。其余用例不依赖这个构造器。
- 未运行完整 Envoy、在线决策模型、从请求到回执的网络测试和跨服务的 observe/apply 集成测试。这里没有重放本地三档触发器，也未进行真实模型调用或 SWE-bench 判分。
