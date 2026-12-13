# gpt-6-luna 三档 RouteFM 回放

仅开局选档，复用 [30 题配对实验](../fixed-effort-30/plan.md) 的 90 条官方判分轨迹。每题每档一次，费用来自原始 cost_nano，包含失败轨迹，不含本地计算和本轮独立连通性请求。未重新跑 SWE-bench，结果不能推断中途切档收益或新网关价格。

冻结 [RouteFM](https://github.com/LAMDA-Model-Reuse/RouteFM/tree/b5622a07628a8fb9a9495c34916da6f0efb13a20) BGE 版。每档画像由公开题面向量、历史是否解决及费用组成。逐题留出排除同题全部三档，按仓库留出排除同仓库全部记录。预测质量取最大值，分数没有校准为通过概率。只按当前题面决策。profiles.npz 为完整支持库，评测中必须过滤目标题。上线前注意同题异名、重复任务与数据版本。

| 策略 | 逐题留出 通过数 / 美元 | 按仓库留出 通过数 / 美元 |
|---|---|---|
| Low | 13 / 0.074711 | 13 / 0.074711 |
| Medium | 18 / 0.186063 | 18 / 0.186063 |
| High | 19 / 0.256516 | 19 / 0.256516 |
| 历史平均通过率最高 | 17 / 0.250756 | 18 / 0.252481 |
| 5 近邻平均通过率最高 | 18 / 0.192201 | 17 / 0.177690 |
| RouteFM | 18 / 0.257497 | 19 / 0.244146 |
| 允许质量分差 0.02 | 16 / 0.182917 | 18 / 0.180594 |
| 允许质量分差 0.05 | 13 / 0.114205 | 15 / 0.128298 |
| 允许质量分差 0.10 | 13 / 0.089800 | 13 / 0.089800 |

分差实验为探索性附加规则，在与最高质量分差不超过阈值的档位中选历史平均费用最低者。同分按 Low、Medium、High 顺序。逐题与按仓库两种协议共用这 30 题。逐题选档 0/3/27，按仓库 0/1/29。后者全部节省来自 sphinx-doc__sphinx-11510，三档都失败。仅 3 题 Medium 与 High 结果不同，逐题留出只选对其中 1 题。没有证据支持替换固定 Medium。

## 复现

在独立 Python 环境安装上述固定版本 RouteFM 的 bge extra。实测 torch 2.15.0+cpu、transformers 5.27.0。首次需下载官方路由器和 BAAI/bge-base-en-v1.5，之后可设 HF_HUB_OFFLINE=1。issues.json 是 SWE-bench Verified 的 instance_id 到 problem_statement 的 JSON 映射。只需公开题面。在 agent-router 根目录运行

```sh
python research/routefm-effort/replay.py issues.json --output scratch-routefm
python -m research.routefm-effort.check issues.json
```

check 使用提交的 results 及 task.json，通过 Step06 Group 检查每题首个选档、强制档位请求头及重复选择复用。30/30 一致。CPU 四线程排除首题，预编码后选档 p50/p95 11.4/14.4 ms，含题面编码的模拟状态选档 932/1303 ms，不含主模型或工具。仅建议 external_task。加载插件需确保仓库根目录可导入、依赖和权重就绪。未验证真实网关端到端执行。
