# Step 06 任务提示词

新实验默认使用 `official-devskills`。选择一次后，整批任务及恢复进程沿用同一份清单。不会改动其他实验的 `config/calibration.yaml`。

| 版本 | `--prompt-profile` | 用途 |
|---|---|---|
| P0 | `legacy` | 复核原 18 题和 36 题。保留原先固定 pytest 的指令 |
| P1 | `auto-tests` | 仅删掉指定 pytest 的短语，保留运行相关测试的要求 |
| P2 | `official` | 使用适配后的 mini-SWE-agent 2.4.6 原生工具模板 |
| P3 | `official-devskills` | 在 P2 系统提示词中加入七条 DevSkills 行为建议，任务模板、协议和预算与 P2 相同 |
| P4 | `official-openai` | 在 P2 系统提示词中加入 OpenAI SWE-bench 指导，与 P3 独立 |

## 来源与改动

[本地模板](prompts/swebench.yaml) 取自实验服务器已安装的 [mini-SWE-agent v2.4.6 原生模板](https://github.com/SWE-agent/mini-swe-agent/blob/v2.4.6/src/minisweagent/config/benchmarks/swebench.yaml)。上游文件的 SHA-256 记录在模板头部，随附 [MIT 许可](prompts/mini-swe-agent.LICENSE.txt)。

沿用官方系统说明、问题占位符、源码边界、复现步骤和边界情况验证。将多工具示例和显式推理输出要求换成现有的单次原生 Bash 调用协议。按断网容器的实际能力说明依赖条件，使用仓库自己的测试入口。保留原有补丁导出、检查、提交方式及其预览开关。未向模型暴露官方隐藏测试、判分脚本或参考补丁。

### DevSkills

[七条指令](prompts/devskills.txt) 根据 Hu 等人的 [Analyzing and Mitigating Cost-Inefficient Behaviors in Coding Agents，附录 A.4.2](https://arxiv.org/html/2609.30725v1#A1.SS4.SSS2) 改写。和论文一样，在系统提示词中一次加载。模型自行执行这些建议，执行器不会拦截调用或替模型提交补丁。

七项内容依次为明确读取目的、复用已有结果、局部编辑、确认测试入口、保存日志、复用复现脚本、终止无效循环。为适配单次工具协议，省略每次读取前的口头说明。保留测试退出码，允许针对不稳定测试做有理由的复测。要求分清环境问题、断言失败和零测试，避免把未验证的结果当作成功。

### OpenAI

[P4 指令](prompts/openai.txt) 根据 [OpenAI GPT-4.1 Prompting Guide 的 SWE-bench Verified 示例](https://developers.openai.com/cookbook/examples/gpt4-1_prompting_guide#sample-prompt-swe-bench-verified) 改写。采用持续执行、工具查证、逐步规划、根据反馈调试和边界验证。保留当前的时间预算、原生 Bash 接口和提交协议，省略示例中的专用编辑工具及显式思考输出要求。模型与 P2、P3 相同。

## 选择与复核

在 [在线运行目录](README.md#复跑入口) 下使用完整的 `live` 目录，连同 `prompts` 子目录一起部署。分别使用独立的新目录保存不同版本。单机在创建清单时选择版本，例如

```bash
python live/experiment.py --stage probe --out_dir . --prompt-profile official-devskills
```

后续 `--stage generate` 自动读取同一清单。36 题的分布式入口在网关上运行 `python holdout/serve.py --prompt-profile official-devskills`，其余节点复制这份 `manifest.json`。网关仍用原始 `reference.json` 核对基线。18 题多机实验可在运行目录运行以下命令生成新的文件清单，保留历史目录原样。

```bash
sha256sum live/design.py live/experiment.py live/__init__.py live/review.py live/search.py live/plan.json live/prompting.py live/prompts/swebench.yaml live/prompts/devskills.txt live/prompts/openai.txt > frozen.sha256
```

每个版本内部保留 `base`、`review`、`tools`、`both` 四组。比较提示词时只比较相同处理组。清单保存基础模板，非历史版本同时保存版本名和哈希。每条轨迹的 `options.json` 记录搜索工具探测和补丁预览改变后的实际模板。复核时重新生成这些变化，并校验系统与用户消息。

提示词只改变给模型的操作建议。Django 和 SymPy 的原生测试结果采集仍受 [原执行器限制](../redundancy/ENVIRONMENT.md)。没有额外运行模型，也不能从历史成绩推算新版本的成本或通过率。
