# LiteLLM 的调用边界

正式环境保留 mini-SWE-agent 安装的 [LiteLLM 1.113.2](https://pypi.org/project/litellm/1.113.2/)。[复核脚本](lite_boundary.py) 在导入后校验版本及三个文件的完整 SHA-256。与工作区 [LiteLLM ee40830d](https://github.com/BerriAI/litellm/tree/ee40830dd8847dc02e1623ba84104f564d4eadd5/litellm) 统一换行后比较，`jev_classifier.py` 相同，`router.py` 和 `complexity_router.py` 有差异。实验依赖安装版本。

| 组 | 调用的上游源码 | 由实验框架提供 |
|---|---|---|
| 复杂度 | [Complexity](native_adapters.py) 调用 `ComplexityRouter.aclassify` 和 `get_model_for_tier`，保留 Jev 四选一问题、响应类型和分档。若进入意外的回退分支即中止检查。 | 本地 Open-Jev 客户端和可见状态摘要。SIMPLE、MEDIUM、COMPLEX、REASONING 依次用 Low、Medium、High、High。 |
| 模型别名 | [aliases](routing.py) 让原生 `litellm.Router` 注册三个逻辑模型，再读回别名对应的上游模型与推理强度。 | 实验 004 的 Session Policy 做决策。执行主请求走统一网关及缓存策略。别名只负责映射，无法单独解释与 Session Policy 之间的通过率差异。 |

## 实际 HTTP 边界检查

从 `research/pro-v2-luna` 运行 `python -B -m survey.lite_boundary 1`。数字为已部署工作机。脚本通过 SSH 将本文件送入单独进程。该进程忽略外部密钥、禁止连接非本机地址，仅使用随机端口的本地假服务与合成输入，正式网关、Jev 服务和判分均不参与。未给真实任务添加请求。

2026-12-20 在 llm-router-1、llm-router-2 分别运行一次，两台均通过以下检查。

- 直接执行原版 `Router.acompletion`，按 Low、High、Medium、Low、Medium、High、Low 切换。假服务逐次核对 7/7 个 HTTP 请求。模型名都是 `gpt-6-luna`，三档值正确，system、user 消息完全一致。正式路径没有替换为这个额外的转发层。
- 向实际复杂度路由器注入四个确定性的判别结果，4/4 个层级和别名映射符合预期。判别问题指纹为 `10f87fadeaa568a3d95f7727ba32bf3a7b1a986dc43928fb9af481ad3e4f6d98`。
- 一次格式重试沿用 Medium，判别次数为 0。

这些检查验证参数能否到达 HTTP 请求，并未测量上游推理 Token、前缀缓存命中或解题效果。真实请求另由 [audit.py](audit.py) 对账。
