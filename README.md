# agent-router

这是一个仅依赖 CPU 的 FastAPI 网关。智能体将 `base_url` 指向 `http://127.0.0.1:8000/v1`，请求模型 `auto-router` 即可使用自动路由。Chat Completions 与 Responses 共用会话历史、分类器和切档策略。网关支持普通 JSON 与流式 SSE。Chat 客户端可按档位配置接入 Responses 上游。

要预览同一模型的三个思考档位、核对每次请求的费用或回放执行证据，请参阅[统一计量与任务进展](docs/step01-step02.md)。文档中的预览与回放命令不调用模型。

## 多轮编程实验与消融对比

在项目根目录打开 PowerShell。先同步依赖，把 `.env.example` 复制成 `.env`，填入上游服务的密钥，并在 `config/profiles.yaml` 中配置服务实际支持的模型和费率。已有 `.env` 时保留原文件。

```powershell
python -m uv sync --locked --group smoke
if (!(Test-Path .env)) { Copy-Item .env.example .env }
# 填好 .env 和 config/profiles.yaml 后启动网关，保持此窗口运行
python -m uv run --no-sync --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在第二个 PowerShell 窗口运行下面的命令。三组实验使用同一道题，各自使用独立的会话和题目副本。每次重跑整组命令会生成新的运行编号。

```powershell
$py = '.\.venv\Scripts\python.exe'
$run = [guid]::NewGuid().ToString('N').Substring(0, 8)
& $py scripts/demo_agent.py --task lower_bound --session-id "auto-full-$run" --stream
& $py scripts/demo_agent.py --task lower_bound --session-id "no-handoff-$run" --ablation no_handoff --stream
& $py scripts/demo_agent.py --task lower_bound --session-id "fixed-low-$run" --force-profile low --stream
& $py scripts/analyze_logs.py --group-by prefix --output logs/comparison.md
Get-Content logs/comparison.md -Encoding UTF8
```

智能体默认通过本地网关的 `/v1/responses` 请求 `auto-router`，等同于指定 `--api responses`。`--stream` 启用 SSE，省略时接收普通响应。每一步都携带同一会话 ID，并在 `input` 中按顺序重发用户消息、模型输出（含加密推理项和工具调用）及本地工具结果。网关据此执行观察遮蔽、防锚定交接和前缀缓存估算。使用 `--api chat` 可验证 Chat Completions 客户端链路，示例配置会将该链路桥接到同一 Responses 上游。

可选题目为 `lower_bound` 和 `merge_intervals`。智能体读取题面文件，根据 pytest 的失败输出修改题解，再运行题目测试验证修复。每一步打印路由档位、决策路径、切换、交接、遮蔽、决策耗时和工具摘要。`--max-steps` 默认是 10，`--keep-workspace` 可保留本次运行的临时目录。工具可读取副本中的 `solution.py` 和 `test_solution.py`，仅允许改写 `solution.py`。题解限于纯算法语法，完整测试由当前 Python 在独立子进程中运行，超时为 12 秒。模型请求使用本地网关配置的上游，正常运行会产生相应的模型调用费用。

`analyze_logs.py` 默认读取 `logs/routing.jsonl`。无分组参数时输出整体汇总，`--group-by session` 逐会话对比，`--group-by prefix` 按实验名称汇总多次运行。例如，`auto-full-868b6d79` 和 `auto-full:deadbeef` 都计入 `auto-full`。组名与运行编号之间可以使用 `-`、`:` 或 `_`。编号支持纯数字、至少八位的十六进制串和标准 UUID。可用 `--input` 指定另一份日志。在 Windows PowerShell 中，使用上面的 `Get-Content` 命令按 UTF-8 查看中文报表。

HTTP 成功率按返回 200 的请求数计算，流完成率只统计流式请求中正常完成的比例。决策耗时 P95 取从小到大排序后第 `ceil(0.95 × 样本数)` 个值。首字延迟均值只使用有效测量。缓存命中率按缓存输入词元数之和除以输入词元数之和计算。空行和无效记录分别计数，警告写入标准错误。

## 在 deepswe 运行 SWE-bench 批量对比

**1. 本地开发与推送。** 在本地 `main` 按功能暂存改动。新文件可用 `git add -- 文件路径` 加入对应提交。每次提交前检查暂存内容并运行全量离线测试，完成后推送到 GitHub。

```powershell
git add -p
git diff --cached --stat
python -m uv run --offline --no-sync pytest -v
git commit -m "feat: 说明本次功能改动"
git push origin main
```

**2. 服务器只读部署。** 通过 `ssh deepswe` 登录 Linux 服务器。以下命令假定仓库位于 `~/llm-router` 的 `main` 分支，首次部署可先运行 `git clone https://github.com/Psychopeople/llm-router.git ~/llm-router`。后续部署只用快进拉取更新源码。网关与评测器使用独立的 Python 环境。服务器需能使用 Docker，并能访问数据集、镜像源和配置的模型上游。

```bash
cd ~/llm-router
git pull --ff-only origin main
uv sync --locked --no-dev --python 3.11
# 首次安装评测环境
test -x ~/swe-venv/bin/python || uv venv --python 3.11 ~/swe-venv
uv pip install --python ~/swe-venv/bin/python 'mini-swe-agent==2.4.6' 'swebench==5.0.2'
docker info > /dev/null
```

在服务器上准备仅自己可读的 `~/.config/agent-router/upstream.env`，其中设置实际配置所引用的上游密钥变量。也可直接复用服务器已有的项目 `.env`，这种情况下可把下方 `--env-file` 的路径换成 `.env`。若需使用服务器专属档位或费率，可在同一文件中将 `ROUTER_CONFIG_PATH` 指向仓库外的 YAML。评测器通过 `litellm_textbased` 把 Bash 操作写入消息正文，使用占位值 `router-local` 连接本机网关。依赖和容器说明见 [mini-swe-agent 批量运行指南](https://mini-swe-agent.com/latest/usage/swebench/) 和 [SWE-bench 评测指南](https://www.swebench.com/SWE-bench/guides/evaluation/)。

**3. 在 tmux 内运行。** 先运行 `tmux new -s swebench`，再在会话内执行以下命令。`--dry-run` 只打印命令与目录规划。示例选取 Verified 测试集的前 10 题，各组使用相同题集，并发数为 2。`--run-eval` 会在生成补丁后运行 Docker 判分。

```bash
cd ~/llm-router
run_id="verified-$(date -u +%Y%m%dT%H%M%SZ)"
printf '%s\n' "$run_id"
.venv/bin/python scripts/run_swebench_suite.py --run-id "$run_id" --slice 0:10 --run-eval --dry-run
uv run --no-sync --env-file "$HOME/.config/agent-router/upstream.env" python scripts/run_swebench_suite.py \
  --run-id "$run_id" --subset verified --split test --slice 0:10 --workers 2 --run-eval
```

按 `Ctrl-b` 再按 `d` 可离开会话，稍后用 `tmux attach -t swebench` 查看进度。默认实验组为 `low`、`high`、`auto-router`、`auto-router+no_handoff`、`auto-router+no_cache_penalty`。可用 `--models` 传入逗号分隔的组名，用 `--filter` 按题号正则筛选，或用 `--subset lite` 切换数据集。模型名可组合消融标志，如 `auto-router+no_slow_path+no_masking`。网关会把模型后缀与 `X-Router-Ablation` 请求头中的开关取并集。省略 `--run-eval` 时仍会生成预测和路由统计，待判分的指标显示为 `—`。

每次运行写入 `experiments/<run_id>/`。根目录的 `manifest.json` 记录实际选题，空补丁仍计入总题数。`routing.jsonl` 逐请求记录原始模型标签 `experiment_tag`，各组目录保存 `preds.json` 和 Docker 判分汇总 `evaluation.json`。复用外部网关时，先将 `ROUTER_LOG_PATH` 指向新运行目录下的 `routing.jsonl` 并启动网关。确认日志为空，再以相同的 `--run-id` 和 `--port` 加上 `--no-manage-gateway` 运行批量脚本。

`report.md` 将各组的通过率、相对 `low` 和 `high` 的性能恢复率（PGR）、相对 `high` 的成本节省率并排展示。缓存命中率使用上游实际报告的缓存输入词元和输入词元计算。报表还列出各档位调用数及占比、切换、交接、遮蔽、决策耗时和首字延迟。以下命令可以从已有产物重新生成报表。

```bash
.venv/bin/python scripts/analyze_logs.py --input "experiments/$run_id/routing.jsonl" --group-by tag
.venv/bin/python scripts/eval_merge.py "experiments/$run_id" --output "experiments/$run_id/report.md"
```

**4. 把报告拉回本地。** 在本地 PowerShell 将 `$runId` 替换为服务器打印的运行编号，然后拉取并查看报表。

```powershell
$runId = 'verified-20261211T120000Z'
scp "deepswe:llm-router/experiments/$runId/report.md" "./$runId-report.md"
Get-Content "./$runId-report.md" -Encoding UTF8
```

## Run on Windows

From PowerShell, install the project dependencies and prepare the upstream credential file.

```powershell
Set-Location 'D:\WorkSpace\PaperPerpro\agent-router'
# One-time bootstrap if uv is missing
python -m pip install --user uv
python -m uv sync --locked --group smoke
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
notepad config\profiles.yaml
```

Set `OPENAI_API_KEY` in `.env` to your provider key. In the YAML, set `base_url` to the provider's API root (including its version prefix), and set each `upstream_model` to a model your endpoint serves. The sample `gpt-6-luna` ladder and its prices illustrate the configuration. Adjust the effort values and prices for your provider. A keyless local endpoint can use `api_key_env: ""`.

```powershell
python -m uv run --no-sync --env-file .env uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a second PowerShell window, run the SDK smoke test. It lists models and sends two completions, one ordinary and one streamed, to the configured upstream.

```powershell
Set-Location 'D:\WorkSpace\PaperPerpro\agent-router'
python -m uv run --no-sync python scripts/smoke_test.py
```

On Linux, run the same `uv sync` and `uv run` commands from the project directory and use `cp -n .env.example .env` for the initial copy. The gateway reads upstream credentials from its process environment. Clients using the OpenAI SDK can supply a placeholder client-side key for this local gateway. Bind to loopback for local use. Deploy behind an authenticated ingress if you expose the chat, debug, or reload routes to others.

## Routes and controls

| Method and path | Behavior |
| --- | --- |
| `POST /v1/chat/completions` | 按档位的 `upstream_api` 转发到 Chat 或桥接到 Responses，向客户端返回 Chat JSON 或 SSE。 |
| `POST /v1/responses` | Route native Responses input and forward it to the selected provider's `/responses` endpoint. |
| `GET /v1/models` | List the virtual model and each directly selectable profile ID. |
| `GET /health` | Report service status and loaded profile IDs. |
| `POST /admin/reload` | Read and validate the full YAML file, then atomically replace the process's profile pool. In-flight requests finish using their original settings. |
| `POST /debug/dry_run` | Accept either request shape. Preview the local recommendation, final profile, switching costs and context edits against the last committed state. The preview performs no dispatch or session update. `signals.would_consult_judge` flags an uncertain request eligible for the slow path. |

`X-Force-Profile` overrides both automatic selection and tool-capability filtering. For ordinary selection, requests with tools use profiles with `supports_tools: true` (the default). If no profile supports tools the gateway keeps the full pool. The fast classifier scores the head and tail of the latest user or tool text. Routine prompts select the lowest tier, intermediate work selects a middle tier, and runtime failures, consecutive errors or a repeated tool action select the highest eligible tier. YAML order breaks ties within a tier.

Supply `X-Session-Id` or use the deterministic ID derived from the system/developer prefix and first user message. Responses continuations can also inherit a session from their parent response. Steps start at 1. Valid nonnegative `X-Agent-Step` and `X-Tool-Error-Count` headers override the inferred step and failure streak. Each batch of parallel tool results counts as one action. A failure in any result marks that action as failed.

A real request advances session state after successful delivery. An upstream failure, premature EOF or client disconnect before stream completion leaves the last successful turn available for retry. Requests in the same session wait for the preceding outcome. Other sessions can dispatch concurrently, and dry runs can read the last committed state while a stream is open.

Routed JSON and SSE responses expose `X-Routed-Profile`, `X-Route-Reason`, `X-Route-Path`, `X-Decision-Ms`, `X-Session-Id`, `X-Switch-Triggered`, `X-Handoff-Triggered`, and `X-Masking-Triggered`. The last three are `true` or `false`. The context flags report edits to the forwarded request. The preview and JSONL records use the corresponding snake_case fields.

Each process caches up to 4,096 committed sessions for 30 minutes since their last commit. State includes eight recent tool signatures and the estimated size of the last forwarded prompt after context edits. Restarts clear the cache. Use one worker or session affinity when consecutive requests must share history.

## Switching and context

These settings in `config/profiles.yaml` apply to both APIs.

```yaml
policy:
  lambda_up: 0.2
  lambda_down: 0.8
  downgrade_cooldown_steps: 2
  hysteresis_margin: 0.0005  # USD per turn
context_engineering:
  masking:
    enabled: true
    keep_recent_tool_outputs: 3
    min_chars_to_mask: 800
    mask_batch_stride: 6
    mask_high_water_chars: 12000
    mask_on_cache_switch: true
  handoff:
    enabled: true
    max_assistant_chars: 240
```

The policy compares the candidate's `cache_group` with the group recorded on the previous successful turn, including across config reloads. A shared group has zero recomputation penalty. Across groups, the penalty is reusable prefix tokens × the target's uncached input rate per token × `(1 − cache_discount)`. Reusable tokens are capped at the smaller of the previous prefix estimate and the current prompt estimate.

- **Upgrade.** The router weighs the penalty by `lambda_up` and compares it with the estimated cost of retrying the current input once on the previous profile. Two consecutive errors or a detected tool loop allow an immediate upgrade. A completed routing decision that moves up a tier arms the downgrade cooldown.
- **Downgrade.** Active errors and loops hold the current tier. Each healthy step consumes one cooldown step. Once the incoming cooldown is zero, estimated input and output savings on the current turn, less `lambda_down` times the penalty, must exceed `hysteresis_margin`.
- **Preview.** Inspect `switch_penalty_details` for `recommended_profile`, `final_profile`, `direction`, `same_cache_group`, raw and weighted penalties in USD, net savings, cooldown before and after, and `blocked_by`. An explicitly requested eligible profile bypasses automatic switching. `X-Force-Profile` also bypasses capability filtering.

The input forecast prices the current prompt at each profile's input rate. The optional per-profile `expected_output_tokens` prices a typical output, including billed reasoning tokens, at its output rate. It defaults to zero, so existing profiles use an input-only forecast. The sample effort ladder uses illustrative estimates of 128, 384 and 768 output tokens so it can downgrade even when the tiers share a token price. Replace those estimates with workload measurements. Billing telemetry always uses upstream-reported usage.

观察遮蔽保护系统消息与首条用户任务。后续纯文本 `user` 观察和 `tool` 结果共用最近保留窗口。同缓存组续跑时，超出保留窗口和长度阈值的新增观察累计到 6 条或 12,000 字符才整批推进遮蔽边界。切换缓存组时，`mask_on_cache_switch` 允许提前推进。正常完成后提交的 `masked_until_index` 从 1 起算，0 表示尚未遮蔽；追加历史且边界冻结时，既有占位符的字节保持一致。审计中的 `masking_triggered` 包括重放既有遮蔽，可结合边界是否前移判断本轮是否新增遮蔽。旧工具文本替换为 `[Masked tool output from earlier step: N chars omitted]`，旧用户观察则保留开头和结尾。恢复升级时，防锚定交接保留失败证据、工具参数及实际执行的 Bash 命令，清理当前失败序列中的推测性说明。mini-swe-agent 带返回码的观察属于当前动作序列，新的用户任务划定下一段边界。可通过 `create_app(handoff_strategy=...)` 传入自定义 `HandoffStrategy`。

### 跨推理档位复用缓存

示例配置中的 `gpt-6-luna` 三个档位共用一个 `cache_group`。各档位设置 `upstream_api: responses` 后，使用 Chat Completions 的客户端仍可按原协议发送请求和消费普通或流式响应。网关把消息、工具调用与结果转换为上游 Responses 格式，再把输出及用量转换回来。其他档位的 `upstream_api` 默认为 `chat`。

对于已验证支持 `configuration_update` 的上游，可启用 `use_configuration_update: true`。客户端逐轮追加完整历史时，首次成功请求锁定顶层 `reasoning.effort`。后续切档在最新输入前插入更新项，并在以后各轮的原位置重放。同一档位续跑不新增更新项。网关保留客户端的 `prompt_cache_key`，缺省时使用会话 ID，并使用 `truncation: disabled`。审计中的`profile` 和 `target_effort`可用于核对切档，实际命中量以 `cached_tokens` 为准。

Use comma-separated flags in `X-Router-Ablation` on either API or in a dry run. Flags ignore case and surrounding whitespace.

| Flag | Effect for this request |
| --- | --- |
| `no_slow_path` | Use the fast classifier without consulting the judge. |
| `no_cache_penalty` | Zero the cache penalty and directional weight and skip the cooldown check. The active-error and minimum-savings downgrade checks still apply. |
| `no_handoff` | Preserve weak-model assistant prose and apply the ordinary masking rules. |
| `no_masking` | Keep all tool output text verbatim. |

## Native Responses API

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="local")
reply = client.responses.create(
    model="auto-router",
    instructions="Use the verified inventory.",
    input="Which files are ready?",
    extra_headers={"X-Session-Id": "inventory-42"},
)
print(reply.output_text)
```

`input` 支持字符串或原生输入项列表。函数、自定义工具和 Shell 的调用及结果参与路由判断。网关保留推理项和引用项的位置，并在传递原生项、调用 ID 和上游扩展字段时应用相应的上下文编辑。省略 effort 时，网关采用所选档位的目标推理强度，并保留 `reasoning.summary` 等字段。启用跨档位缓存共享时，目标强度可能由历史中的更新项指定。 设置 `stream=True` 可接收 `response.output_text.delta` 和 `response.completed` 等原生事件。 [OpenAI Responses API reference](https://developers.openai.com/api/reference/resources/responses/methods/create)

Each process remembers the session and upstream base URL for the latest 4,096 successfully completed Responses IDs. A known `previous_response_id` restores its session and limits automatic routing to that upstream. An explicit `X-Session-Id` overrides the session choice. If a reload removes all profiles for that upstream, automatic routing returns HTTP 400. Unknown or evicted parent IDs get a stable session derived from the ID. For those IDs, the caller can select the upstream that owns the stored response.

## Optional slow judge

The sample configuration disables the judge. To enable it, set `slow_judge.enabled` and configure its endpoint, model and credential. The fast path returns immediately at or above `cascade.fast_confidence_threshold` (default 0.8). On an uncertain turn, the judge receives up to three recent user, assistant or tool messages plus selected numeric and boolean signals, clipped to 8,000 characters by default. System messages are excluded. Send `X-Router-Ablation: no_slow_path` to force the local decision for a request.

| Protocol | Endpoint and response |
| --- | --- |
| `jev` | POST to the exact `base_url` with `model`, eligible `candidates` (ID and tier), and a clipped `context` string. Return one JSON target such as `{"profile":"high"}` or `{"tier":3}`. |
| `openai_chat` | POST to `/chat/completions` under the configured API root. Return the same JSON target as the assistant message content. |

The default judge deadline is 800 ms. A timeout, HTTP failure or invalid target uses the fast decision and records `fallback_slow_error`. Three consecutive failures open the process-wide breaker. While open, uncertain requests use `fallback_breaker_open` without contacting the judge. After 30 seconds one probe can run. Success closes the breaker and failure restarts the cooldown. Reloading the same judge settings preserves its breaker. Normal decision paths are `fast_rule`, `slow_judge`, `forced`, and `explicit`.

Inspect a route from PowerShell without a provider key.

```powershell
$payload = @{ model = 'auto-router'; messages = @(@{ role = 'user'; content = 'Say hello' }) } | ConvertTo-Json -Depth 8
Invoke-RestMethod 'http://127.0.0.1:8000/debug/dry_run' -Method Post -ContentType 'application/json' -Body $payload
Invoke-RestMethod 'http://127.0.0.1:8000/admin/reload' -Method Post
```

## Profiles and telemetry

Each profile has a unique `id`, integer capability `tier`, `upstream_model`, and `cache_group`. It can override the root `base_url` and name its own credential via `api_key_env`. Set provider options such as `reasoning_effort` in `extra_body`. To configure a heterogeneous pool, assign the profiles different upstream models or URLs. Set the root `include_stream_usage` to `false` for providers that cannot accept the injected stream option.

Chat Completions 和 Responses 请求各产生一条审计记录。`ROUTER_LOG_PATH` 可覆盖默认文件 `logs/routing.jsonl`，网关正常关闭时会写完队列中的记录。日志包含原始模型标签 `experiment_tag`、路由档位、状态、耗时和词元数。`analyze_logs.py --group-by tag` 可直接按标签汇总，历史记录缺少标签时单列为“未记录标签”。审计不记录提示内容、模型输出或凭据。

- `decision_ms` measures signal extraction and profile selection, including the judge round trip when used. `ttft_ms` measures time from gateway request entry to the first forwarded content or tool-call delta. Keepalives and role-only frames do not count. For non-streamed responses it is `null`. `total_ms` records elapsed gateway processing time.
- Token counts come from upstream usage. Responses `input_tokens`, `output_tokens`, `input_tokens_details.cached_tokens`, and `output_tokens_details.reasoning_tokens` map to the shared `prompt_tokens`, `completion_tokens`, `cached_tokens`, and `reasoning_tokens` fields. An interrupted stream can end before usage arrives. Missing measurements are `null`. Reasoning tokens are counted once.
- 原生转发路径先传递 SSE 字节再观测。Chat 桥接路径将 Responses 事件转换为 Chat 数据块，并从终止事件提取上游用量。原生 Responses 观测器增量读取事件类型与 `response.usage`，即使终止事件中重复的输出超过 64 KiB 也能提取用量，用量对象本身上限为 64 KiB。原生 Chat 观测器跳过超过此大小的单个事件，用量仅出现在超大事件中时可能缺失。
- `cache_discount` is the fraction of the input price paid for a cached token, so `0.25` means one-quarter of the uncached rate. Estimated cost is `((prompt - cached + cached × cache_discount) × cost_in_per_1m + completion × cost_out_per_1m) / 1,000,000`. An unreported cached count contributes zero discounted tokens to this estimate.
- For SSE, `http_status_code` is the HTTP status sent to the client. `stream_outcome` and `status_code` record how the stream ended. An error event produces `upstream_error` (502) even if a completion marker follows. Chat streams finish on `[DONE]` or a finish reason for every requested choice. Native streams finish on `response.completed`, `response.failed` or `response.incomplete`. A provider-declared incomplete response retains its HTTP status. Premature EOF produces `incomplete` (502). Early client disconnects, transport errors and timeouts retain audit codes 499, 502 and 504 respectively.

## Offline tests

After dependency setup, run the suite from the project directory.

```powershell
python -m uv run --offline --no-sync pytest -v
```

The fixtures connect the gateway, judge and mock provider entirely in process. Streaming tests hold the upstream open until the downstream receives content. Seven-turn tests exercise both APIs through repeated failures, a recovery handoff, cooldown, downgrade, and masking. Tests use temporary YAML and log files and require no provider credentials.
