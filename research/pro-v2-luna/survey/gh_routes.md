# gh-aw 单模型工作流路由

两组每题只在模型首个请求前决定一次档位，随后整题沿用。工具调用和格式重试不重新选档。主模型固定为 GPT-6 Luna。下列规则在生成与判分前确定。

## GH Table

AWF v0.29.25 的 [cost-balanced.json](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/routing/cost-balanced.json) 包含 169 个分类候选、160 条排序和 240 个标签组合。每个组合只保留第一个提供商为 OpenAI 且档位属于 Low、Medium、High 的候选。如果排名靠前的候选档位是 XHigh，跳过该项。保留候选的原名、表中排序记录序号和候选序号，序号均从 0 开始。只继承思考档位，实际不会请求表中的 Sol 或 Terra。

1. 从第一条用户消息的 `<pr_description>` 提取公开题面，剔除相同的样例、环境和操作指令。如果直接传入题面，原样处理。
2. 按 [heuristics.go](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/heuristics.go) 的动作关键词、匹配顺序和范围词表计算 `task_type`、`scope`。证据不足时保留 `unknown`，不会强制给出修复任务标签。
3. 原版关键词规则对 `task_complexity` 返回未知。本组复用 [实验 003 的 Vela 六维推理](../vsr/README.md) 中的难度信号，按 0～4 就近取整，半整数向上，依次对应 trivial、easy、medium、hard、expert。仅取 `signal["difficulty"]`。不会读取数据集提供的难度、答案或成绩。Vela 在此处代替原版的分类服务，路由表本身保持冻结。
4. 调用 `gh_routes.table(opening, signal)`，以三个标签的组合查询 [gh_table.json](gh_table.json)。例如 `fix/subsystem/easy`、`fix/subsystem/medium`、`fix/subsystem/hard` 分别映射为 Low、Medium、High。

`gh_routes.projection` 接受上述原表和 Go 词表两个文件的原始字节，先校验 SHA-256，再生成随附数据。当前文件保留全部 240 个组合，便于审计未触发的分支。

## GH Adaptive

[上游选择器](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy/adaptive-select.js) 对同模型不同档位的候选按模型名去重。这里把三个档位注册为不同的逻辑别名，使同一个执行模型能够参加挑战。优先顺序为 Medium、Low、High。一个 SWE 修复工作流共用一个历史范围，初始在任档位为 Medium。采用逐题串行、始终获得一个探索时隙的条件，只有上一题结束且取得正式结果才能推进历史。未实现 GitHub Actions 的并行排队、日历窗口和多工作流隔离服务。

- `gh_routes.adaptive(history)` 仅接收本组截至上一题的完整有序列表。每条包含 `effort`、`solved` 和 `usd`。要求使用正式二元判分和该题模型总费用，环境异常或待判分不能当作失败。函数从冷启动重建决策历史，拒绝与前序选择不符的档位。调用方须保证按唯一题目顺序输入，不重复追加。返回的 `incumbent` 是拟任档位，`tests_used` 是当前决定之前已用的探索次数。
- 使用 [gh-aw 的历史更新规则](https://github.com/github/gh-aw/blob/48701bc5869d8454b76eed3728aada772bb06d5f/actions/setup/js/routing_history.cjs)。同一工作流全部判分推动时间，每个旧结果乘以 0.98 的间隔次方。单档保留最近 50 个结果。成本首次取实测值，以后每次取 90% 旧估计加 10% 新实测。若拟接任的档位在这次实际执行中失败，写回时取消接任。
- 成功率的先验为 Beta(4.5, 0.5)，用衰减后的成功和失败次数更新。期望成功率记作 p，乐观率取 p 加一个后验标准差，上限 0.999。成本分数为 `(C + V × (1 − p)) / p`，越小越好。
- 沿用上一轮 Session Policy 的失败代价 0.005 美元，将 AWF balanced 的 500 个内部记分单位换算到这个尺度。三个档位调用同一模型，单价相同，但输出长度不同。未测过的档位以在任档位实测费用乘以 [独立 100 题画像](../../routefm-150/original/episodes.csv) 的题均费用比来估算。三个画像总费用分别为 214441810、467278500、665986855 纳美元。已有本组实测费用后使用本组记录。画像不提供本实验的成功标签。
- 最近一次成功且有实测费用的对手，其期望成本分数严格低于在任档位的乐观成本分数时，才可以接任。然后考察剩余候选，乐观成本分数低于当前在任档位时，选分数最低者进行一次测试。限制为本组总计最多 20 次挑战，预算耗尽后关闭新探索，仍允许已有证据促成接任。这一全组上限比上游每候选的测试上限更严格。
- 根据首次判分即刻更新，未使用其他实验组的成绩。结果依赖题序和实际反馈。该组衡量一串工作流的整体表现，不能把每题当作互相独立的静态预测。

## 离线核验

在 `research/pro-v2-luna` 下执行 `python -B -m unittest survey.test_gh_routes -v`。本地 10 项单测覆盖输入、端点分档、标签冲突、失败撤销接任、历史衰减、成本平滑、预算与非法反馈。若需核对上游源码，再将 [固定版存档](https://codeload.github.com/github/gh-aw-firewall/tar.gz/3381f70dbeb470e488e07b02e2672bafbbef0dd0) 的本地路径置入环境变量 `AWF_ARCHIVE`，并确保 Node 可执行。此时额外校验上游文件摘要、240 项映射与词表，并用原始 JavaScript 选择器复算 32 组各 50 个合成状态。2026-12-19 核对共 1,600 次，档位、动作角色、理由和拟任档位零差异。该核验使用相同的 Python 历史汇总、别名、价格和探索权限，范围限于选择器，不代表完整 GitHub 服务复现。

## 上游许可

档位表、关键词和选择规则来自上述 GitHub Next 开源项目。

```text
MIT License

Copyright (c) 2025 GitHub Next

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
