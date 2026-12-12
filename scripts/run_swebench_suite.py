"""在独立 Python 环境中按组运行 mini-SWE-agent 和 SWE-bench Docker 评测。"""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
MODELS = "low,high,auto-router,auto-router+no_handoff,auto-router+no_cache_penalty"
DATASETS = {"verified": "princeton-nlp/SWE-Bench_Verified", "lite": "princeton-nlp/SWE-Bench_Lite"}
# 判分器 5.x 从官方题库读取镜像、测试脚本和日志解析器，按清单中的题号对齐预测。
EVAL_DATASETS = {"verified": "SWE-bench/SWE-bench_Verified", "lite": "SWE-bench/SWE-bench_Lite"}
MINI = "minisweagent.run.benchmarks.swebench"
HARNESS = "swebench.harness.run_evaluation"


def options(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subset", choices=DATASETS, default="verified")
    parser.add_argument("--split", default="test")
    parser.add_argument("--slice", default="", help="依 mini-SWE-agent 的切片语义，例如 0:2")
    parser.add_argument("--filter", default="", help="匹配实例 ID 起始位置的正则表达式")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--models", default=MODELS, help="逗号分隔的网关模型标签")
    parser.add_argument("--swe-venv", type=Path, default=Path("~/swe-venv"))
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--run-id", default=datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    parser.add_argument("--output-root", type=Path, default=Path("experiments"))
    parser.add_argument("--manage-gateway", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--run-eval", action="store_true", help="生成补丁后调用官方 Docker 评测")
    parser.add_argument("--dry-run", action="store_true", help="显示各组命令和输出位置")
    args = parser.parse_args(argv)
    args.models = [name.strip() for name in args.models.split(",")]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", args.run_id):
        parser.error("--run-id 须为可用于 Docker 容器名称的单个目录名")
    if (any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*", name) for name in args.models)
            or len(args.models) != len(set(args.models))):
        parser.error("--models 须为互不重复的模型标签")
    if not 0 < args.port <= 65535 or args.workers < 1:
        parser.error("--port 须为有效端口且 --workers 须为正整数")
    try:
        re.compile(args.filter)
        if args.slice:
            selection = slice(*(int(v) if v else None for v in args.slice.split(":")))
            selection.indices(0)
    except (ValueError, TypeError, re.error) as exc:
        parser.error(f"选题条件无效：{exc}")
    return args


def swe_python(venv: Path) -> str:
    return str(venv.expanduser().resolve() / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


def select_instances(dataset: str, split: str, pattern: str, interval: str, output: str) -> None:
    """在评测虚拟环境中运行上游的过滤器，固定各组共用的分母。"""
    from datasets import load_dataset
    from minisweagent.run.benchmarks.swebench import filter_instances

    rows = load_dataset(dataset, split=split).select_columns("instance_id")
    chosen = filter_instances(list(rows), filter_spec=pattern, slice_spec=interval)
    ids = [row["instance_id"] for row in chosen]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("筛选结果为空或包含重复实例 ID")
    Path(output).write_text(json.dumps(ids), encoding="utf-8")


def benchmark_env(run_dir: Path) -> dict[str, str]:
    """只向数据选择、推理和评测子进程传递系统及 Docker、数据集所需设置。"""
    allowed = {
        "PATH", "HOME", "USER", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
        "APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE",
        "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY",
        "XDG_RUNTIME_DIR", "HF_HOME", "HF_HUB_CACHE", "HF_DATASETS_CACHE", "HF_ENDPOINT",
        "HF_HUB_OFFLINE", "HF_DATASETS_OFFLINE",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    bypass = env.get("no_proxy", env.get("NO_PROXY", ""))
    env["no_proxy"] = env["NO_PROXY"] = ",".join(filter(None, (bypass, "127.0.0.1", "localhost")))
    env.update(MSWEA_GLOBAL_CONFIG_DIR=str(run_dir / ".mini"), MSWEA_SILENT_STARTUP="1",
               PYTHON_DOTENV_DISABLED="1", PYTHONUTF8="1")
    return env


def gateway_env(run_dir: Path) -> dict[str, str]:
    """支持单行 KEY=value 和成对引号。环境变量优先，值直接传给子进程。"""
    env = os.environ.copy()
    env_file = ROOT / ".env"
    if env_file.is_file():
        for number, line in enumerate(env_file.read_text(encoding="utf-8-sig").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
            if not match:
                raise ValueError(f".env 第 {number} 行格式无效")
            key, value = match.groups()
            if value.startswith(('"', "'")):
                quoted = re.fullmatch(r"""(['"])(.*?)\1\s*(?:#.*)?""", value)
                if not quoted:
                    raise ValueError(f".env 第 {number} 行引号未闭合")
                value = quoted.group(2)
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
            env.setdefault(key, value)
    env["ROUTER_LOG_PATH"] = str(run_dir / "routing.jsonl")
    return env


def ready(port: int, owner: str | None) -> bool:
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=1) as response:
            if owner and response.headers.get("X-Suite-Owner") != owner:
                return False
            data = json.load(response)
            return isinstance(data, dict) and data.get("status") == "ok" and isinstance(data.get("profiles"), list)
    except (OSError, ValueError):
        return False


def gateway_cmd(args, owner: str) -> list[str]:
    return [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port",
            str(args.port), "--header", f"X-Suite-Owner:{owner}"]


@contextmanager
def gateway(args, run_dir: Path, *, config_path: Path | None = None) -> Iterator[None]:
    if not args.manage_gateway:
        if not ready(args.port, None) or not (run_dir / "routing.jsonl").is_file():
            raise RuntimeError("外部网关须健康，并将 ROUTER_LOG_PATH 设为本次实验的 routing.jsonl")
        yield
        return

    owner = uuid4().hex
    env = gateway_env(run_dir)
    if config_path is not None:
        env["ROUTER_CONFIG_PATH"] = str(config_path.resolve())
    with subprocess.Popen(gateway_cmd(args, owner), cwd=ROOT, env=env,
                          start_new_session=os.name != "nt",
                          creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0) as proc:
        try:
            deadline = time.monotonic() + 30
            while True:
                if proc.poll() is not None:
                    raise RuntimeError("本次网关启动失败，请检查端口和配置")
                if ready(args.port, owner):
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("等待本次网关健康检查超时")
                time.sleep(0.2)
            yield
            if proc.poll() is not None:
                raise RuntimeError("本次网关在推理期间退出")
        finally:
            if proc.poll() is None:
                try:
                    if os.name == "nt":
                        proc.send_signal(signal.CTRL_BREAK_EVENT)
                    else:
                        proc.terminate()
                    proc.wait(timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    proc.kill()
                    proc.wait()


def mini_cmd(args, run_dir: Path, model: str) -> list[str]:
    return [swe_python(args.swe_venv), "-m", MINI, "--subset", args.subset, "--split", args.split,
            "--slice", args.slice, "--filter", args.filter, "--workers", str(args.workers),
            "--output", str(run_dir / model), "--model", model, "-c", "swebench_backticks.yaml",
            "-c", str(ROOT / "config" / "miniswe_swebench.yaml"),
            "-c", f"model.model_kwargs.api_base=http://127.0.0.1:{args.port}/v1",
            "-c", f"model.model_kwargs.extra_headers.X-Router-Experiment-Group={args.run_id}/{model}"]


def eval_cmd(args, group: Path, ids: list[str]) -> list[str]:
    return [swe_python(args.swe_venv), "-m", HARNESS, "--dataset_name", EVAL_DATASETS[args.subset],
            "--split", args.split, "--predictions_path", str(group / "preds.json"),
            "--run_id", args.run_id, "--max_workers", str(args.workers), "--instance_ids", *ids]


def complete_predictions(group: Path, ids: list[str]) -> None:
    """保留 mini 的原生字典格式，为初始化失败等没有记录的实例补上空补丁。"""
    path = group / "preds.json"
    predictions = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(predictions, dict) or predictions.keys() - set(ids):
        raise ValueError(f"{group.name} 的预测与选题清单不符")
    for iid in ids:
        if iid not in predictions:
            predictions[iid] = {"instance_id": iid, "model_name_or_path": group.name, "model_patch": ""}
    write_json(path, predictions)


def write_json(path: Path, data) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    temp.replace(path)


def collect_evaluation(group: Path, run_id: str, ids: list[str]) -> None:
    reports = (group / f"{group.name}.{run_id}.json",
               group / "logs" / "run_evaluation" / run_id / "results.json",
               group / "logs" / "evaluation" / run_id / "results.json")
    for path in reports:
        if path.is_file():
            report = json.loads(path.read_text(encoding="utf-8"))
            if (set(report.get("submitted_ids", [])) != set(ids)
                    or not isinstance(report.get("resolved_ids"), list)
                    or not set(report["resolved_ids"]).issubset(ids)):
                raise ValueError(f"{group.name} 的官方评测结果与选题清单不符")
            write_json(group / "evaluation.json", report)
            return
    raise RuntimeError(f"{group.name} 缺少官方评测汇总文件")


def show(cmd: list[str]) -> None:
    print(subprocess.list2cmdline(cmd) if os.name == "nt" else shlex.join(cmd), flush=True)


def run(args) -> None:
    run_dir = args.output_root.expanduser().resolve() / args.run_id
    manifest = run_dir / "manifest.json"
    selected = run_dir / "instance_ids.json"
    choose = [swe_python(args.swe_venv), str(Path(__file__).resolve()), "_select", DATASETS[args.subset],
              args.split, args.filter, args.slice, str(selected)]
    merge = [sys.executable, str(ROOT / "scripts" / "eval_merge.py"), str(run_dir),
             "--output", str(run_dir / "report.md")]
    if args.dry_run:
        print(f"实验目录 {run_dir}\n路由日志 ROUTER_LOG_PATH={run_dir / 'routing.jsonl'}")
        show(choose)
        if args.manage_gateway:
            show(gateway_cmd(args, "dry-run"))
        else:
            print(f"检查外部网关 http://127.0.0.1:{args.port}/health")
        for model in args.models:
            show(mini_cmd(args, run_dir, model))
            if args.run_eval:
                print(f"工作目录 {run_dir / model}")
                show(eval_cmd(args, run_dir / model, ["<manifest.json 中的全部 instance_ids>"]))
        show(merge)
        return

    run_dir.mkdir(exist_ok=True, parents=True)
    if any(p.name != "routing.jsonl" or p.stat().st_size for p in run_dir.iterdir()):
        raise ValueError("实验目录已有结果，请使用新的 --run-id")
    # 排他创建清单，防止两个进程同时使用同一实验目录。
    manifest.touch(exist_ok=False)
    env = benchmark_env(run_dir)
    subprocess.run(choose, cwd=run_dir, env=env, check=True)
    ids = json.loads(selected.read_text(encoding="utf-8"))
    write_json(manifest, {"run_id": args.run_id, "subset": args.subset, "split": args.split,
                          "filter": args.filter, "slice": args.slice, "groups": args.models,
                          "instance_ids": ids})
    selected.unlink()
    with gateway(args, run_dir):
        for model in args.models:
            group = run_dir / model
            group.mkdir()
            subprocess.run(mini_cmd(args, run_dir, model), cwd=group, env=env, check=True)
            complete_predictions(group, ids)
            if args.run_eval:
                subprocess.run(eval_cmd(args, group, ids), cwd=group, env=env, check=True)
                collect_evaluation(group, args.run_id, ids)
    subprocess.run(merge, cwd=ROOT, env=env, check=True)


def main(argv=None) -> int:
    args = options(argv)
    try:
        run(args)
    except subprocess.CalledProcessError as exc:
        print(f"子进程失败，退出码 {exc.returncode}", file=sys.stderr)
        return exc.returncode if exc.returncode > 0 else 1
    except (OSError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


def terminate(signum, frame):
    """让任务管理器的终止信号走与命令异常相同的进程回收路径。"""
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    if sys.argv[1:2] == ["_select"]:
        select_instances(*sys.argv[2:])
    else:
        signal.signal(signal.SIGTERM, terminate)
        raise SystemExit(main())
