# 从路由表到历史反馈，gh-aw 能在同一模型的三档间探索吗？

正式实验把查表与历史自适应分开比较。这里补测把两者接在一起的情况。**这是决策回放**，不生成补丁、不运行正式判分，也不新增模型账单。[逐步输出](awf_controller.csv) 能按序号与 [正式到达顺序](workflow.csv) 连接。

## 哪些代码真的跑了

1. [Python 主机](gh_controller.py) 核对开局 SHA-256 并提取 PR 正文，沿用正式查表组的 Vela 难度标签。运行原 Go 标签提取、[Table.Route](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/router/route.go) 和原始 cost-balanced 表。只向 Go 提供 GPT-6 Luna 的 Low、Medium、High。为隔离选项顺序影响，另保留 Medium、Low、High 固定顺序作为对照。
2. [JS 适配器](gh_controller.cjs) 每题创建原版 [createRoutingController](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy/routing-controller.js)。用同一份模型元数据构造三档清单。分类执行入口返回已取得的标签，规划接口按原始 Go 返回的顺序映射上游候选 ID。两套接口均在内存中连接，持久化回调用内存接收，不触发外部请求。
3. 原版 [控制流程](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy/routing-controller-pipeline.js#L96-L178) 校验候选、调用可用性检查、选择普通首选、调用自适应选择器并产生回执。本轮三个档位可用。另做合成用例拒绝首选，检查是否按原始排名递补。每次创建控制器都将 run 调用两次，确认返回同一个 Promise、只解析一次、检查三次资格、只提交一次回执。分类降级或隐式回退会中止测试。
4. 每一路有独立历史。返回不可更改的选择后，才在另一进程读取**历史固定档**里该档位、该题的解决结果及费用。原版 gh-aw 的 `receiptBound` 和 `applyRun` 逐条确认，下一题用 `buildSummary` 重建历史。当前结果、未来任务和其他档的结果都不交给正在做决定的控制器。第 50 题同样使用所选历史固定档的记录，与正式实验里未出分的第 21 题自适应补丁相互独立。
5. 保留 005 的探索额度、balanced 设置和独立 100 题画像的相对报价。未使用在线分类服务、真实供应商准入、云端价格目录或 GitHub 工作流部署。回放对比侧重模型命名、候选顺序和初始化，不代表上游生产系统的解决率。

## 六路对照

| 代码 | 候选名字 | 排序 | 初始常用档 |
| --- | --- | --- | --- |
| aliases_fixed | 三个逻辑名 | 固定 | Medium |
| aliases_ranked | 三个逻辑名 | 原版表 | Medium |
| aliases_cold | 三个逻辑名 | 原版表 | 空 |
| model_fixed | 相同 Luna 名 | 固定 | Medium |
| model_ranked | 相同 Luna 名 | 原版表 | Medium |
| model_cold | 相同 Luna 名 | 原版表 | 空 |

两个固定排序组的档位、角色、原因须逐一复现之前直接调用选择器的结果。其余组只改变表中对应条件。上游在[探索候选列表](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy/adaptive-select.js#L286-L305)按基础模型名去重。因此同一个模型的多个档位可通过入口检查，但不能互相充当新模型来探索。本轮仅提供 Luna 时，50 个任务的表内首选均为 High。这一现象取决于本轮题目和候选池。

## 运行

在 `research/pro-v2-luna` 下按[冻结版本](gh_native.md)准备 Go、Node 22.16.0 和已核验的源代码归档。首次运行 `python -B -m survey.gh_pipeline_build --fetch` 取得锁文件中的五个运行依赖。工具仅下载这些公开包的归档，使用上游锁文件和独立 SHA-256 双重校验，不运行安装脚本。以后不需要网络。控制器从固定归档解压到临时目录，测完自动清理。

~~~powershell
python -B -m unittest survey.test_gh_controller
python -B -m survey.gh_controller
~~~

第一条命令包含独立的输入、迟到回执、重复投递、禁用首选和归档篡改测试。第二条命令还需要所有生成记录与历史固定档账本。正式报告复核时同样执行六路共 300 个选择，公开表只含标签、哈希、排名、选档、控制器原因及选中档位的历史反馈。
