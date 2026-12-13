# Step 06 · 两项执行优化的在线对照

> 本页历史结果使用 `legacy`。新建实验可通过 [--prompt-profile](PROMPTS.md) 选择任务模板，旧目录恢复时沿用原清单。

[实测结果](RESULTS.md)　·　[分组及原始镜像标识](plan.json)　·　[前一次离线测算](../RESULTS.md)

这套执行器只在本目录的实验中启用。这两项改动未接入项目的路由、缓存或网关默认配置。使用已冻结的 Step 04 v2 环境，避免把并行开发的改动带进本次比较。

## 实验设置

从上一轮主实验的 78 条轨迹按题目去重，得到 SWE-bench Verified 的 18 道开发题，Astropy 与 Sphinx 各 9 题。四组全部重新生成，一题四组在同一台机器生成。每次从原始代码和空白会话开始。预先轮换四组执行顺序，按整题分配给各机器。补跑只用于传输中断，可能晚于同题其他组。后续恢复进程对本地转发连接加了关闭长连接的请求头，未调整模型、路由、提示或预算。

| 组别 | 导出补丁时预览 | 搜索工具提示 |
|---|---|---|
| base | 关，要求分步导出、查看、提交 | 关 |
| review | 开 | 关 |
| tools | 关 | 开 |
| both | 开 | 开 |

- [review.py](review.py) 修改收尾说明，仍要求模型核对补丁并自行提交。成功执行单独的 `git diff -- 路径 > patch.txt` 且无其他输出时，执行器检查文件类型、大小、实时差异和文件状态，把完整内容和短状态附在同一条工具返回中。如果发生了修改、截断或异常，保留原始返回并要求另读。模型自己合并命令的情况单独统计。这里的预览含义是模型可见，无法据此证明模型理解了每一行。
- [search.py](search.py) 在实际 shell 里用一次 `type -P` 探测 rg、grep 和 find。确定缺少 rg 时才在初始说明里列出可用替代方式。不会重写模型命令或额外请求模型。探测失败则保留原任务。
- 固定 `gpt-6-luna`、`auto-progress` v2、native bash、单次输出上限 16,384 token，关闭慢路径、观察遮蔽和交接。每次最多 30 步、1,800 秒、0.10 美元。超限、未提交和未修复均计失败。策略相同，实际推理强度和缓存命中随轨迹自然变化。
- 每个生成节点先在独立容器中验证预览、变更后回退和工具探测。真实运行的预览次数单独取自日志。探测样例没有调用模型。
- [grade.py](grade.py) 用 SWE-bench 5.0.2 官方评测器在新容器评估每份非空补丁，校验原始提交、镜像、脚本、输出、测试 ID、修复测试与回归测试。没有补丁的尝试无需运行测试。辅助判分只使用已保存的预测，未再调用模型。同一提交有重复验证时仅取一份。第五台服务器单独解析全部非空提交的原始测试日志，与完整官方结果的哈希核对，不重复生成。

## 核算和复查

金额以纳美元存储，除以 10⁹ 得美元。每百万 token 使用实验原价表，未命中输入 0.10 美元，缓存读取 0.01 美元，普通与长时写入分别为 0.125 和 0.25 美元，输出 0.50 美元。推理 token 已经计入输出。计费的格式错误按回执保留。不包括服务器租金、测试容器和人工成本。模型请求使用量有记录，最终账单折扣未知。

1. [campaign.py](campaign.py) 将四台生成机的请求、进度、工具、轨迹、补丁、判分和回执逐条核对。首次运行对应初始 72 条，单独标出无回执失败。
2. 只有能同时证实最后一次请求连接中断、无网关回执、无用量且未提交时才可在新目录独立补跑。复原后的 72 条只使用每组每题首个未中断的结果。保留达到上限的结果。另报四组首次都没有传输中断的整题子集。中断前已知费用独立汇总。所有首轮、补跑和二次中断均存档。
3. [compare.py](compare.py) 用各组总费用计算相对节省。正值表示省钱，分母固定为同批题的基线。每解决一题的费用包含失败成本。按题配对、在仓库内有放回抽样 20,000 次，种子 61213。通过变化使用双侧精确 McNemar 检验。首轮如有价格缺失，不据此裁决策略优劣。小样本不能证明等效。
4. [publish.py](publish.py) 输出本地 HTML 和逐题对照表。请求表只给出哈希、统计和事件类型，不收录工具正文、补丁或密钥。独立查看和模型合并依据命令模式识别，完整补丁可见性另按逐字核对。

在项目根目录运行下列命令可复核本地快照。输出目录需使用新名称，证据文件采用独占创建。

```powershell
$run = 'experiments/step06-live-18x4-20261213T0527Z'
.venv/Scripts/python.exe -m pytest -q studies/step06
.venv/Scripts/python.exe -m studies.step06.live.campaign "$run/snapshots/final" "$run/verify"
.venv/Scripts/python.exe -m studies.step06.live.publish "$run/snapshots/final" "$run/verify" "$run/parse/final/parsed.json"
```

原始轨迹和评测输出存于已忽略的实验目录。仓库 [evidence](evidence/) 中仅放核算后的结果。脱离实验环境可运行 `python -m studies.step06.live.recheck studies/step06/live/evidence` 复核公开表的算术、配对与计费。

## 复跑入口

需要 Linux、Docker、SWE-bench Verified 数据缓存、[plan.json](plan.json) 中对应的镜像和实验原有模型权限。冻结源码清单位于 `experiments/step04-v2-12x2-20261212T1044Z/source.txt`。文件树从其 `frozen` 副本还原到运行目录的 `code` 下，保留 `source.txt`。本目录作为 `live` 放在旁边。程序校验源码清单及文件内容、基准镜像、评测版本和路由配置。依赖使用 mini-swe-agent 2.4.6、LiteLLM 1.113.2、SWE-bench 5.0.2 和 datasets 5.2.0。

单机复跑可用 [experiment.py](experiment.py) 的 `--stage probe` 验证环境，然后在网关环境使用 `--stage generate --out_dir . --workers 2`，默认跑完整 18 题。单机判分使用无上游凭据的 SWE 环境运行 `python live/grade.py --out_dir .`。单机账目使用 `audit.collect` 和 `compare.compare`。运行真实模型会产生新费用。

本次多机采用 [fleet.py](fleet.py) 中的固定分组。deepswe 跑第 1 至 6 题并提供本地网关，其余三台生成机通过私有 SSH 转发调用，llm-router-3 只核对日志。主机和其他节点的网关分别记录在 `routing.jsonl` 和 `fleet/routing.jsonl`。补跑和辅助判分入口分别为 [resume.py](resume.py) 和 [supplement.py](supplement.py)。[crosscheck.py](crosscheck.py) 的 `pack` 和 `verify` 用于在本地准备、校验独立复核，解析进程只需原始测试日志、补丁和缓存的公开数据集。
