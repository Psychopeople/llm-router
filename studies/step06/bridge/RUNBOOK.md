# Step06 独立实验运行手册

以下命令从仓库根目录开始，示例使用 Linux shell。Windows 也可在仓库根目录用 `.venv\Scripts\python.exe` 执行回放与 pytest。完整接口与学习边界见 [README](README.md)。

## 1. 先离线验收

```bash
python -B -m studies.step06.bridge.replay
python -B -m studies.step06.bridge.replay --snapshots experiments/step06-wide-20261213T1143Z/snapshots
python -B -m pytest -q -p no:cacheprovider studies/step06
```

第一条仅需 Python 3.11+ 标准库，预期打印 low、medium、high。第二条只对本地完整历史按请求前缀回放内置模拟路由，不提交新请求、不读判分文件。历史包含 P2 和 P3，回放使用之前实际观测到的上下文和档位，不能用于估算换策略后的收益。第三条使用网关项目虚拟环境。未分发原始轨迹或冻结源码时，相关 pytest 用例会标明 skip，不能把跳过算作通过。

## 2. 生成独立部署

- 使用已有 Step04 v2 冻结源 `experiments/step04-v2-12x2-20261212T1044Z/{source.txt,frozen/}`。也可以传 `--source /archive/step04-v2`，要求具备上述两项。原始快照和历史轨迹是本地实验资产，新 Git 检出需要另备。部署器验证源清单及逐文件 SHA-256，不直接使用其他 Agent 正在修改的 app 代码。
- 网关使用现有网关项目虚拟环境和 Git。worker 复用已经缓存数据和镜像的 Step06 Linux 环境，版本固定为 mini-swe-agent 2.4.6、swebench 5.0.2、litellm 1.113.2、datasets 5.2.0。需要 Docker、`sha256sum`、原 SWE-bench Verified 和 mini 对应格式的离线数据集。worker 不持有主模型密钥。
- 每个配置文件对应一个组。`group` 必须唯一。复制 [dynamic.json](dynamic.json) 后，只需替换组名与外部模块工厂或 HTTP 地址。工厂包需预装到 worker 的 Python 环境。不要在配置、日志或 Git 中保存密钥。
- 题目文件为 JSON 数组。只复制 `issue`、`base_commit`、`host`、`image` 四项。示例 [wide/cases.json](../wide/cases.json) 分配给 llm-router-1、llm-router-2、llm-router-4 各 8 题。单机测试可另存一个仅含该机已缓存题目的子集。不同组始终运行同一批题目，在每台机器上轮换组次序。

```bash
umask 077
D=/srv/experiments/s6-study-001
B=studies/step06/bridge
python -B -m studies.step06.bridge.deploy "$D" --cases studies/step06/wide/cases.json \
  --groups "$B/fixed.json" "$B/dynamic.json"
```

目录必须全新。将部署产物在网关和每个 worker 各保留一份，目录最后一级均为 `s6-study-001`。先分发未打补丁的副本，再启动网关。绝对路径的上级目录可不同。禁止让两端共用同一个 `code/`。网关只对自己的副本调用 [native.gateway.prepare](../native/gateway.py)，应用并校验 [progress.patch](../native/progress.patch)。worker 保留冻结源码原版。不要覆盖正在运行的实验目录。不同运行使用不同名称、端口和输出目录。

## 3. 在独立测试副本检查执行器与网关

以下命令各自在步骤 2 的独立测试副本目录执行。使用相应机器已激活的虚拟环境。测试路径不需要上游凭据，网关进程运行期间端口只监听回环地址。

```bash
# worker
python -B -m studies.step06.bridge.check_worker
# 若题目清单含 scikit-learn__scikit-learn-13135 且本机已有该镜像
python -B -m studies.step06.bridge.check_worker --docker
# gateway，在新的测试副本做进度、切档和失败回滚检查
python -B -m studies.step06.bridge.check_gateway
```

若需要核验真实 LiteLLM 客户端与网关的连接，另外使用一对测试副本。先在网关执行 `python -B -m studies.step06.bridge.check_link gateway --port 23807`。从 worker 转发 `ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:23807:127.0.0.1:23807 deepswe`，其中 deepswe 为示例网关。再从 worker 的另一个终端执行 `python -B -m studies.step06.bridge.check_link worker --port 23807`。两端在同机且使用独立副本和虚拟环境时可省去转发。测试服务通过 MockTransport 拦截所有模拟上游请求，客户端先核对离线身份。结束后关闭测试进程与临时转发。

## 4. 正式实验准备

正式部署不要复用测试目录。进入各机的部署目录。网关从进程环境读取冻结配置指定的 `OPENAI_API_KEY`，不要把凭据复制到 worker。清除可能覆盖冻结配置的 `ROUTER_CONFIG_PATH`。本节启动服务与准备镜像均不生成模型回答。

```bash
# gateway
cd /srv/experiments/s6-study-001
unset ROUTER_CONFIG_PATH
python -B -m studies.step06.bridge.run gateway --port 23806
```

网关会写 `manifest.json`。仅将此文件原样分发至每个已准备的 worker 根目录，不要将打过补丁的网关代码打包给 worker。以下以 llm-router-1 为例，其他机器替换成题目文件中的主机名。按实际位置设置 `HF_DATASETS_CACHE` 或复用本地 `runtime/datasets`。

```bash
# worker
cd /srv/experiments/s6-study-001
unset OPENAI_API_KEY ROUTER_CONFIG_PATH
export HF_DATASETS_CACHE=/path/to/existing/datasets
python -B -m studies.step06.bridge.run prepare --host llm-router-1
# 在独立终端保持本机到网关的回环转发
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:23806:127.0.0.1:23806 deepswe
```

`prepare` 核验版本、清单、题面来源、镜像 ID、基础提交和干净工作区，写 `pins/<iid>.json`。生成容器使用 `--rm --network=none --pull=never`。不向容器注入监控插件。网关、路由服务和正式评测均在被测项目容器外运行。

## 5. 仅在获准付费后运行

**以下命令会产生主模型费用。本轮验收没有执行这条命令。** 没有 `--allow-paid` 的 worker 命令会在生成前拒绝执行。即使路由器是示例 Cycle，执行下面的正式 worker 仍会调用真实主模型。

```bash
python -B -m studies.step06.bridge.run worker --host llm-router-1 --port 23806 --allow-paid
```

每题每组独立使用 gpt-6-luna、P2 官方模板、最多 30 次请求、单次最多输出 16,384 Token、费用阈值 $0.10、时限 1,800 秒。沿用官方 DefaultAgent 在请求边界检查限制，最后一次响应可能使累计费用超过阈值。另有 SWE-bench 官方判分的独立超时。默认不加载额外提示词。操作者应预先确定每组的训练状态和反馈模式。

每台机器顺序执行，先生成再用 [live.grade.grade](../live/grade.py) 核验镜像、补丁、测试报告和目标集合。通过或未通过均可产生整题反馈，空补丁列为 empty，基础设施异常中止，不生成伪造的负反馈。只有加载判分数据时才读取完整评测样本。主模型接触的任务数据仅来自原可见题面。

## 6. 对账和配对

保留 `experiment.json` 和网关的 `manifest.json`，将各 worker 的 `pins/`、`runs/`、`scores/`、`evaluation/logs/run_evaluation/` 按原相对路径汇总到一个新目录。复制原始字节，避免换行转换。每题只能有一个所属 worker，发现同名冲突先停下核对。网关的 `fleet/` 可一起归档。

```bash
python -B -m studies.step06.bridge.report --root /srv/archive/s6-study-001 --baseline medium
```

报告输出 JSON。默认比较对象是配置列表第一组。`summary` 含通过率、配对胜负、通过率百分点差、总费用、题均费用、相对总费用节省百分比、Token 分类、档位分布、已提交切换次数、路由延迟 P50/P95。`pairs` 保留每题每组明细。总节省比例等于 100 × (1 − 实验组总费用 / 基线总费用)。缺测时拒绝汇总，基线费用为零时不报节省率。不要按成功子集单独计算平均成本来代替全题比较。

| 位置 | 用途 |
| --- | --- |
| `experiment.json` / `manifest.json` / `pins/` | 组与任务、冻结价表和限制、环境身份 |
| `fleet/routing.jsonl` / `fleet/receipts.jsonl` | 原生网关审计和实际发出档位、已提交状态 |
| `runs/<组>/<题>/inputs/<request_id>.json` | 路由决策前的完整状态，哈希使用 `api.digest` 的规范化 JSON |
| `decisions.jsonl` / `requests.jsonl` | 原始推荐、概率、阶段、约束、耗时、回执、Token 和费用。后者还含真实客户端响应 |
| `attempts.jsonl` / `actions.jsonl` / `progress.jsonl` | 以 calibration_id 关联重试、同批全部实际工具结果和进度。格式错误没有工具行 |
| `*.traj.json` / `options.json` / `environment.json` | 官方轨迹、模板与题面散列、环境身份 |
| `prediction.json` / `result.json` / `scores/<组>/<题>.json` | 提交补丁、总账和核验后的判分。scores 位于部署根目录 |
| `feedback/` / `exceptions.jsonl` / `observer_errors.jsonl` | 回调去重与异常。文件按需创建 |

输入快照、原始工具结果和回调会包含题面、代码及推理服务返回的可见信息，应限制访问。外部组件须受信，Python 插件与 worker 同进程，不提供恶意插件沙箱。不要从评测目录反查答案或把判分日志接入路由状态。

## 7. 异常与复现

- 若回执缺失，按 `session_id` 和 `request_id` 对照两份 fleet 日志及 worker 的尝试与请求日志。worker 只重读回执，不重发模型请求。不确定事件应保留，禁止按免费或失败自动补算。
- 若出现 `feedback/<event_id>` 但没有对应 `.done`，先查服务端持久化记录。不要删除标记后重试。HTTP 接口要求接收端幂等。
- 已有运行目录默认拒绝覆盖，不提供自动续跑或恢复内存中的学习状态。需要复现时使用全新实验名，固定输入、配置、模型版本及初始权重。逐题学习跨机器时需自行规定更新顺序。
- 原 [native/run.py](../native/run.py) 与 [wide/run.py](../wide/run.py) 仍是历史复现实验入口。新观测方式与原插件方式的数据可见性不同，对照实验请在同一版 bridge 内重跑各组。不要拿历史 P3 成绩当成新的固定 Medium 成绩。


## 8. 汇总的核验范围

每条请求以组名、题号、会话和请求号关联输入、决策、尝试、进度、请求内嵌回执。固定组以配置为准，纯外部组以推荐为准，有约束时以约束输出为准。auto_progress 允许网关改变推荐。费用按整数纳美元核对，正式清单另用冻结价表重算。诊断会给出对应的组、题和请求号。

建议归档两个原始文件 `fleet/receipts.jsonl` 和 `fleet/routing.jsonl`。只要文件存在，对应的每个请求都必须有唯一且相符的原始记录。报告的 `gateway_ledgers` 标明实际核对过的文件，空列表表示只有 worker 侧的证据，无法独立确认网关原件。核验用于发现账本矛盾，不能证明所有副本和价表都未被同时重写。
