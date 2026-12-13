# Step 06 任务提示词

新实验默认使用 `official`。选择一次后，整批任务及恢复进程沿用同一份清单。不会改动其他实验的 `config/calibration.yaml`。

| 版本 | `--prompt-profile` | 用途 |
|---|---|---|
| P0 | `legacy` | 复核原 18 题和 36 题。保留原先固定 pytest 的指令 |
| P1 | `auto-tests` | 仅删掉指定 pytest 的短语，保留运行相关测试的要求 |
| P2 | `official` | 使用适配后的 mini-SWE-agent 2.4.6 原生工具模板 |

## 来源与改动

[本地模板](prompts/swebench.yaml) 取自实验服务器已安装的 [mini-SWE-agent v2.4.6 原生模板](https://github.com/SWE-agent/mini-swe-agent/blob/v2.4.6/src/minisweagent/config/benchmarks/swebench.yaml)。上游文件的 SHA-256 记录在模板头部，随附 [MIT 许可](prompts/mini-swe-agent.LICENSE.txt)。

沿用官方系统说明、问题占位符、源码边界、复现步骤和边界情况验证。将多工具示例和显式推理输出要求换成现有的单次原生 Bash 调用协议。按断网容器的实际能力说明依赖条件，使用仓库自己的测试入口。保留原有补丁导出、检查、提交方式及其预览开关。未向模型暴露官方隐藏测试、判分脚本或参考补丁。

## 选择与复核

在 [在线运行目录](README.md#复跑入口) 下使用完整的 `live` 目录，连同 `prompts` 子目录一起部署。分别使用独立的新目录保存不同版本。单机在创建清单时选择版本，例如

```bash
python live/experiment.py --stage probe --out_dir . --prompt-profile official
```

后续 `--stage generate` 自动读取同一清单。36 题的分布式入口在网关上运行 `python holdout/serve.py --prompt-profile official`，其余节点复制这份 `manifest.json`。网关仍用原始 `reference.json` 核对基线。18 题多机实验的 `frozen.sha256` 清单应包含原始六个文件、`live/prompting.py` 及使用的模板文件。

每个版本内部保留 `base`、`review`、`tools`、`both` 四组。比较提示词时只比较相同处理组。清单保存基础模板，非历史版本同时保存版本名和哈希。每条轨迹的 `options.json` 记录搜索工具探测和补丁预览改变后的实际模板。复核时重新生成这些变化，并校验系统与用户消息。

提示词只改变给模型的操作建议。Django 和 SymPy 的原生测试结果采集仍受 [原执行器限制](../redundancy/ENVIRONMENT.md)。没有额外运行模型，也不能从历史成绩推算新版本的成本或通过率。
