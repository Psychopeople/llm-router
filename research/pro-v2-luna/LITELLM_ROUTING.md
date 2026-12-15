# 实验 003 · LiteLLM 路由与 Luna 思考强度的离线回放

2026-12-15 · LiteLLM 本地提交 `ee40830dd8` · [冻结题单](cases.json) · [四档实测](COMPARISON.md)

## 1. 为什么做

固定 Medium 和 High 都通过了 47/50。Medium 的估算模型费用低 40.21%。下一步要验证，能否只在确实需要时动用 Medium，其他时候用 Low。优先考察无需调用额外判断模型的方案。

本次只读取已有数据，新增付费请求为 0。下表模拟开局选一次、整题固定档位。逐步切档会改变模型输出、工具调用和缓存历史，不能拼接已有轨迹来估计其通过率。

## 2. 得到了什么结果

**默认规则在带模板的输入上给 50 题打出了同一等级。** 自带的学习型分类器能分出不同等级，但选择 Medium 的 7 题只覆盖了 1 道 Medium 通过、Low 未通过的题。建议保留分层参数和停滞检测，另用工具执行状态判断升档。

### 输入与计算方法

- 读取实验 001 的 `local/tasks.tgz`。输入 A 为各题的 `instruction.md`，输入 B 为把相同题面代入原始 `mini.yaml` 的 `agent.instance_template` 后的用户消息。B 使用示例 Linux 环境值，保留系统信息占位符复算时两种分类器的分档均未变。B 是模板近似，不包含实际工具历史。
- 从该版本源码中单独载入并执行默认打分方法、词表、阈值、请求类型分类和成功率预测器。没有启动 LiteLLM 代理，也没有走完整的请求解析、插件、预路由或缓存链路。
- `heuristic` 用默认七维权重、0.15 / 0.35 / 0.60 分界和推理关键词规则。`heuristic_v2` 用 `adaptive_router/classifier.py` 的 `classify_prompt` 和 `TierSuccessPredictor.predict`，加载 `ultrafeedback_tiers.json`，阈值 0.75。
- **本次自定映射**为 SIMPLE 和 MEDIUM 用 Low，COMPLEX 和 REASONING 用 Medium。分类等级和 Luna 档位是两套概念。未按判分调整阈值。分类完成后才查询所选档位的整题首判记录。所有题号从 0 开始。
- 用 [compare.py](compare.py) 的 `audit(ROOT, True)` 核对四档 200 条轨迹。成本沿用实验 002 首判轨迹估算，不含额外未匹配请求、机器、存储和网络。推理 Token 已计入输出。

## 3. 实验表格

| 方案 | Low / Medium 题数 | 通过 | 请求 | 输入 Token | 输出 Token | 推理 Token | 费用 | 较固定 Medium 节省 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 固定 Low | 50 / 0 | 40/50 | 478 | 3,894,083 | 90,960 | 8,745 | $0.153803 | 63.77% |
| 固定 Medium | 0 / 50 | 47/50 | 743 | 12,753,242 | 327,253 | 158,527 | $0.424506 | 0% |
| 规则 · 原始题面 | 4 / 46 | 46/50 | 727 | 12,137,747 | 313,415 | 149,849 | $0.405672 | 4.44% |
| 规则 · 带模板 | 0 / 50 | 47/50 | 743 | 12,753,242 | 327,253 | 158,527 | $0.424506 | 0% |
| V2 · 原始题面 | 50 / 0 | 40/50 | 478 | 3,894,083 | 90,960 | 8,745 | $0.153803 | 63.77% |
| V2 · 带模板 | 43 / 7 | 41/50 | 508 | 4,764,640 | 114,419 | 22,419 | $0.182809 | 56.94% |
| 事后逐题选优，仅作参照 | 43 / 7 | 47/50 | 563 | 7,821,448 | 158,908 | 60,141 | $0.253809 | 40.21% |

最后一行使用已知判分，先选通过的轨迹，再选较便宜的轨迹。它只说明这组固定档位样本的选题空间，在线路由不能提前知道答案。没有把这行作为可实现收益。

| 输入与算法 | SIMPLE | MEDIUM | COMPLEX | REASONING |
|---|---:|---:|---:|---:|
| 原始题面 · 规则 | 0 | 4 | 46 | 0 |
| 带模板 · 规则 | 0 | 0 | 50 | 0 |
| 原始题面 · V2 | 33 | 17 | 0 | 0 |
| 带模板 · V2 | 1 | 42 | 7 | 0 |

### 哪些题值得升档

- Low 和 Medium 都通过 40 题，这 40 题每题均为 Low 更便宜。只有 Low 通过的题为 0 道。
- Low 未通过且 Medium 通过的题号为 10、12、22、26、33、40、46。第 26 号题 Low 遇到 HTTP 400，不能把它解读为思考能力差距。剔除后，仍有 6 个结果不同的样本。
- 带模板的 V2 将 8、10、21、23、24、41、47 交给 Medium。只有第 10 号题得到额外通过。第 21 号两档都失败，其余 5 题 Low 已可解决。
- 原始题面的规则把 8、10、21、24 交给 Low。它在第 10 号丢掉 1 题，仅省约 1.88 美分。
- High 第 47 号题用原轨迹写入命令恢复补丁。该异常不影响 Low 和 Medium 的这次回放。

## 4. 能得到什么结论

1. 模板中的代码示例、命令、工作流固定存在。默认规则忽略系统消息，但这些内容位于用户消息，依然参与打分。建议把原始题面和实时执行状态分别交给路由器，保留主模型的完整提示词。
2. V2 的学习目标是 UltraFeedback 评分至少为 4。它还对四级预测做单调化。Luna 的 None 实测比 Low 更贵，通过率也更高，不能直接把四个档位当作由弱到强且依次变贵的四级候选。
3. 这批数据支持研究 Low 和 Medium 的成本差异。只有 7 条整题结果存在差异，其中一条涉及 API 拒绝。不能用它们训练并在同一题单宣称泛化成功，也没有逐步切档的真实反事实标签。

## 5. LiteLLM 有哪些路由机制

以下路径相对本地 LiteLLM 的 `litellm/`。该版本的 `router.py` 将核心调用委托给 Rust 与 Python 适配层。`router_rust/steps/prerouting.py` 负责内容预路由，`router_rust/steps/selection.py` 负责部署策略的衔接。

### 5.1 先根据输入或执行状态选逻辑目标

| 方案 | 做法 | 迁移到单模型的条件 |
|---|---|---|
| 语义路由 AutoRouter | 把示例和最近的用户提问转为向量，按相似度匹配路线。匹配失败用默认模型。 | 可以改成匹配任务类型。若每步都是同一提问，难反映执行进度。向量服务可能另外收费。 |
| ComplexityRouter | 分类器给出等级，等级指定模型组，并可指定请求参数。 | 不同等级可指向同一模型，在各层写入不同的 `reasoning_effort`。 |
| QualityRouter | 先查关键词，再用规则复杂度映射管理员定义的质量等级。缺档时先上找、再下找，最后用默认模型。 | 要事先设定档位能力。质量等级不会自动从判分中学习。 |
| AdaptiveRouter | 用规则把请求分为七类，按请求类型和模型维护成功率分布，通过 Thompson 采样平衡质量与成本。 | 需让不同档位有独立身份，替换相同的单价信号，重新定义反馈。 |
| Switchyard | 调用可选的 NeMo Switchyard 阶段路由器，在高效与高能力两个模型组之间选择。支持近期窗口、工具语义和可选 Judge。 | 需不同逻辑模型组。可以尝试映射到 Low 和 Medium，必须验证上游档位。 |

### 5.2 ComplexityRouter 的九种分类器

| 配置名 | 实际决策 | 路由本身的开销 |
|---|---|---|
| `heuristic` | 文本长度、代码、推理词、技术词、简单表达、多步骤和问题数量加权。可用关键词强制分层。 | 本地规则 |
| `heuristic_v2` | 综合全局、请求类别、相似输入群体的历史成功率，取第一个超过或达到阈值的等级。 | 内置统计表，本地预测 |
| `llm` | 让判断模型按分类说明和示例直接给出等级。 | 额外模型推理 |
| `heuristic_first` | 本地有证据且落入允许的便宜等级就直接决定。其余交给判断模型。 | 取决于有多少请求不能确定为便宜档 |
| `hybrid` | 本地判断明确时直接使用，靠近边界或证据不足时才询问判断模型。 | 取决于边界附近的请求比例 |
| `capability` | 判断模型预测高效候选整题成功率，根据能力边界上调所需阈值。无有效结果时走能力更强的候选。 | 额外判断调用，可做概率校准 |
| `llm_v2` | 一次判断同时预测两个候选的整题成功率，根据允许的质量差选择。需要两组能力描述、执行框架及预算信息。 | 额外判断调用，实验性方案 |
| `oss_classifier` | 调用 Jev、Laya、Bespoke 或 Databricks 等分类接口获得结构化选择。 | 取决于外部服务或自托管推理 |
| `custom` | 实现异步 `classify(context)`，读取原始或标准化消息，返回等级或放弃决定。 | 可纯本地，也可接现有路由模型 |

### 5.3 部署选择与运行保障

| 方案 | 具体做法 |
|---|---|
| `simple-shuffle` | 在健康部署中按权重随机抽选，未配置有效权重时均匀分配。 |
| `least-busy` | 优先使用在途请求较少的部署。 |
| `usage-based-routing` | 过滤会超过每分钟 Token 或请求数限制的部署，再优先选择已用 Token 较少的部署。 |
| `usage-based-routing-v2` | 同样按用量选择，加入调用前请求计数、并列随机选择等处理。 |
| `latency-based-routing` | 使用历史每输出 Token 延迟或流式首 Token 延迟，在最快附近的候选中抽选。 |
| `cost-based-routing` | 按部署输入、输出单价之和排序。同一 Luna 的档位单价相同，无法据此估算整题成本。 |
| `lar1` | 根据调用方提供的置信度、证据状态和时间类型选择部署类型。它不负责生成可信的置信度。 |

可另外配置优先级组、标签、预算、限流、重试、冷却和回退。服务不可用与代码测试失败应分别处理。部署冷却也不等于控制思考强度切换的冷却。

## 6. 适合本项目的最小方案

先对照固定 Low、固定 Medium 和一条无需额外模型的动态策略。通过 [Step06 接口](../../studies/step06/bridge/api.py) 提供请求前状态。现有 [Pro V2 worker](worker.py) 按进程固定档位，仍需单独接入请求级决策。

1. 初始 Low。路由端单独读取原始题面、最近工具调用、测试结果、修改版本和缓存信息。
2. 借鉴 `complexity_router/stall_detector.py` 的最近 6 次工具调用窗口，以最新调用为准。若同签名出现 3 次且没有新进展，或者同版本出现经验证的重复失败，尝试升至 Medium。工具缺失、传输中断、提交锁和 API 拒绝单列。
3. 升档后先保持到出现可核验的新进展。只在当前版本测试改善、转入常规检查时试降回 Low。首次实验应单独统计升档后救回多少题和新增多少费用。
4. 先离线检查这些信号在失败前是否出现、在成功题上会误触发多少次。离线回放只能评估触发覆盖，无法证明切换会带来因果收益。

### 接入细节

- 等级到主模型档位的参数为 `tiers.<等级>.litellm_params.reasoning_effort`。`classifier_llm_config.reasoning_effort` 控制判断模型。目标部署不接受的参数可能被过滤。保留推荐、网关选择、实际发送与用量核对。
- 若直接接 LiteLLM，检查 `classification_mode: every_request`、`session_affinity: false`、`context_compaction: false`、`max_tokens_from_tier_model: false`，以免固定会话决策或改变原执行预算和提示词。原生停滞升级与会话锁定、只按用户轮次分类互斥。
- 自带缓存成本调整只支持特定的 Anthropic 原生 Messages 路径和缓存证据，限制包括不使用按层参数覆盖。Luna 继续保留已有网关的缓存键和用量核对。
- `adaptive_router/bandit.py` 对完全相同的价格给出相同成本分。单模型要改用按状态估算的后续总费用。阶梯式训练前，先核实低档失败是否真的存在可观测的提前信号。

### 源码入口

| 问题 | LiteLLM 本地路径和行号 |
|---|---|
| 入口与七种部署选择 | `litellm/router.py:1`、`litellm/types/litellm_params.py:48`、`litellm/router_rust/steps/selection.py:288` |
| 九种分类器与阈值 | `litellm/router_strategy/complexity_router/config.py:472,1270` |
| 提取提问、打分、选择层参数 | `litellm/router_strategy/complexity_router/complexity_router.py:707,1822,2112,3095,4919` |
| V2 预测与特征 | `litellm/router_strategy/complexity_router/tier_predictor.py:93,129` |
| 停滞判断 | `litellm/router_strategy/complexity_router/stall_detector.py:107` |
| 档位覆盖与对应测试 | `litellm/router_rust/steps/prerouting.py:1118,1144`、`tests/unit/test_router/core/test_gaps_l14000_selection.py:378,477` |
| 语义、质量、反馈、阶段 | `litellm/router_strategy/` 下的 `auto_router/auto_router.py`、`quality_router/quality_router.py`、`adaptive_router/bandit.py`、`switchyard_router/config.py` |

### 同一模型映射示意

下列片段放在 `auto_router/complexity_router` 的 `complexity_router_config` 下，假设已注册模型组 `luna`。这是上表使用的映射示意，未部署到运行中的网关。这里保留原始输出上限，关闭上下文改写。

```yaml
classifier_type: heuristic_v2
classification_mode: every_request
session_affinity: false
context_compaction: false
max_tokens_from_tier_model: false
tiers:
  SIMPLE:    {model_name: luna, litellm_params: {reasoning_effort: low}}
  MEDIUM:    {model_name: luna, litellm_params: {reasoning_effort: low}}
  COMPLEX:   {model_name: luna, litellm_params: {reasoning_effort: medium}}
  REASONING: {model_name: luna, litellm_params: {reasoning_effort: medium}}
```

不要直接在这份两档映射上套原生单级升档。比如 SIMPLE 升到 MEDIUM 仍是 Low。如果由 Step06 控制，只在 Low 和 Medium 之间切换实际档位，并在模型请求发送前核对。
