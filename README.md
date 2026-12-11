# agent-router

A CPU-only FastAPI gateway for OpenAI-compatible Chat Completions and Responses clients. Point an agent's `base_url` at `http://127.0.0.1:8000/v1` and request `auto-router`. Both APIs use the same session history, classifiers and switching policy. The gateway forwards native JSON or SSE.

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

智能体默认通过本地网关的 `/v1/responses` 请求 `auto-router`，等同于指定 `--api responses`。`--stream` 启用 SSE，省略时接收普通响应。每一步都携带同一会话 ID，并在 `input` 中按顺序重发用户消息、模型输出（含加密推理项和工具调用）及本地工具结果。网关据此执行观察遮蔽、防锚定交接和前缀缓存估算。要对比 Chat Completions，可在上游支持当前推理档位与工具组合时使用 `--api chat`。

可选题目为 `lower_bound` 和 `merge_intervals`。智能体读取题面文件，根据 pytest 的失败输出修改题解，再运行题目测试验证修复。每一步打印路由档位、决策路径、切换、交接、遮蔽、决策耗时和工具摘要。`--max-steps` 默认是 10，`--keep-workspace` 可保留本次运行的临时目录。工具可读取副本中的 `solution.py` 和 `test_solution.py`，仅允许改写 `solution.py`。题解限于纯算法语法，完整测试由当前 Python 在独立子进程中运行，超时为 12 秒。模型请求使用本地网关配置的上游，正常运行会产生相应的模型调用费用。

`analyze_logs.py` 默认读取 `logs/routing.jsonl`。无分组参数时输出整体汇总，`--group-by session` 逐会话对比，`--group-by prefix` 按实验名称汇总多次运行。例如，`auto-full-868b6d79` 和 `auto-full:deadbeef` 都计入 `auto-full`。组名与运行编号之间可以使用 `-`、`:` 或 `_`。编号支持纯数字、至少八位的十六进制串和标准 UUID。可用 `--input` 指定另一份日志。在 Windows PowerShell 中，使用上面的 `Get-Content` 命令按 UTF-8 查看中文报表。

HTTP 成功率按返回 200 的请求数计算，流完成率只统计流式请求中正常完成的比例。决策耗时 P95 取从小到大排序后第 `ceil(0.95 × 样本数)` 个值。首字延迟均值只使用有效测量。缓存命中率按缓存输入词元数之和除以输入词元数之和计算。空行和无效记录分别计数，警告写入标准错误。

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
| `POST /v1/chat/completions` | Select a profile and forward the request. Preserve tools, content parts, extensions, and the upstream model name in the response. |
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
  handoff:
    enabled: true
    max_assistant_chars: 240
```

The policy compares the candidate's `cache_group` with the group recorded on the previous successful turn, including across config reloads. A shared group has zero recomputation penalty. Across groups, the penalty is reusable prefix tokens × the target's uncached input rate per token × `(1 − cache_discount)`. Reusable tokens are capped at the smaller of the previous prefix estimate and the current prompt estimate.

- **Upgrade.** The router weighs the penalty by `lambda_up` and compares it with the estimated cost of retrying the current input once on the previous profile. Two consecutive errors or a detected tool loop allow an immediate upgrade. A completed routing decision that moves up a tier arms the downgrade cooldown.
- **Downgrade.** Active errors and loops hold the current tier. Each healthy step consumes one cooldown step. Once the incoming cooldown is zero, estimated input and output savings on the current turn, less `lambda_down` times the penalty, must exceed `hysteresis_margin`.
- **Preview.** Inspect `switch_penalty_details` for `recommended_profile`, `final_profile`, `direction`, `same_cache_group`, raw and weighted penalties in USD, net savings, cooldown before and after, and `blocked_by`. An explicitly requested eligible profile bypasses automatic switching. `X-Force-Profile` also bypasses capability filtering.

The input forecast prices the current prompt at each profile's input rate. The optional per-profile `expected_output_tokens` prices a typical output, including billed reasoning tokens, at its output rate. It defaults to zero, so existing profiles use an input-only forecast. The sample effort ladder uses illustrative estimates of 128, 384 and 768 output tokens so it can downgrade even when the tiers share a token price. Replace those estimates with workload measurements. Billing telemetry always uses upstream-reported usage.

Masking replaces older tool text longer than the threshold with `[Masked tool output from earlier step: N chars omitted]`. The static prefix through the first user task, later user constraints, the most recent tool outputs, and call IDs are preserved. During a recovery upgrade, the handoff replaces speculative or overly long assistant prose from the failed sequence after the latest user message. Earlier answers, tool evidence, and tool calls with their arguments remain intact. The default strategy is local and deterministic. To supply a custom prose replacement, pass a `HandoffStrategy` to `create_app(handoff_strategy=...)`.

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

Use a string or a list of native messages and items for `input`. Function calls, custom tools and shell calls/results contribute routing signals. Other native items, including reasoning items and item references, pass through in their original positions. Upstream receives native items, call IDs and provider fields, with only applicable context edits. A client-supplied `reasoning.effort` takes precedence. When effort is omitted, the router fills it from the routed profile's `extra_body.reasoning_effort` and preserves other client fields such as `reasoning.summary`. Set `stream=True` to receive native events such as `response.output_text.delta` and `response.completed`. [OpenAI Responses API reference](https://developers.openai.com/api/reference/resources/responses/methods/create)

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

Each Chat Completions or Responses request produces one record in `logs/routing.jsonl`. The asynchronous writer flushes queued records on orderly shutdown. Records contain routing metadata, status, timings, and token counts. Prompts, model output, and credentials are excluded.

- `decision_ms` measures signal extraction and profile selection, including the judge round trip when used. `ttft_ms` measures time from gateway request entry to the first forwarded content or tool-call delta. Keepalives and role-only frames do not count. For non-streamed responses it is `null`. `total_ms` records elapsed gateway processing time.
- Token counts come from upstream usage. Responses `input_tokens`, `output_tokens`, `input_tokens_details.cached_tokens`, and `output_tokens_details.reasoning_tokens` map to the shared `prompt_tokens`, `completion_tokens`, `cached_tokens`, and `reasoning_tokens` fields. An interrupted stream can end before usage arrives. Missing measurements are `null`. Reasoning tokens are counted once.
- The gateway forwards SSE bytes before inspecting them. For a large Responses terminal event, the observer reads the event type and `response.usage` incrementally so the repeated output can exceed 64 KiB. The usage object itself is bounded to 64 KiB. Chat telemetry skips individual events over this limit, so usage reported only inside an oversized Chat event can be absent.
- `cache_discount` is the fraction of the input price paid for a cached token, so `0.25` means one-quarter of the uncached rate. Estimated cost is `((prompt - cached + cached × cache_discount) × cost_in_per_1m + completion × cost_out_per_1m) / 1,000,000`. An unreported cached count contributes zero discounted tokens to this estimate.
- For SSE, `http_status_code` is the HTTP status sent to the client. `stream_outcome` and `status_code` record how the stream ended. An error event produces `upstream_error` (502) even if a completion marker follows. Chat streams finish on `[DONE]` or a finish reason for every requested choice. Native streams finish on `response.completed`, `response.failed` or `response.incomplete`. A provider-declared incomplete response retains its HTTP status. Premature EOF produces `incomplete` (502). Early client disconnects, transport errors and timeouts retain audit codes 499, 502 and 504 respectively.

## Offline tests

After dependency setup, run the suite from the project directory.

```powershell
python -m uv run --offline --no-sync pytest -v
```

The fixtures connect the gateway, judge and mock provider entirely in process. Streaming tests hold the upstream open until the downstream receives content. Seven-turn tests exercise both APIs through repeated failures, a recovery handoff, cooldown, downgrade, and masking. Tests use temporary YAML and log files and require no provider credentials.
