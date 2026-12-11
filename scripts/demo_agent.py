"""通过本地路由网关调用三个工具，在临时练习目录中修复算法缺陷。"""

import argparse
import ast
import builtins
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from openai import APIError, OpenAI


TASKS = {
    "lower_bound": "修复二分查找，使其返回第一个不小于目标值的位置。",
    "merge_intervals": "修复闭区间合并，使端点相同的区间也能合并，并保留原输入。",
}
TEMPLATES = Path(__file__).resolve().parent / "sandbox_tasks"
DIAGNOSTICS = {
    "档位": "X-Routed-Profile", "路径": "X-Route-Path", "切换": "X-Switch-Triggered",
    "交接": "X-Handoff-Triggered", "遮蔽": "X-Masking-Triggered", "决策耗时（毫秒）": "X-Decision-Ms",
}


def tool(name, description, **arguments):
    fields = {key: {"type": "string", "description": hint} for key, hint in arguments.items()}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": fields, "required": list(fields), "additionalProperties": False,
    }}}


TOOLS = [
    tool("read_file", "读取练习源码或测试。", path="当前目录内的相对路径"),
    tool("write_file", "覆写练习源码，测试只读。", path="solution.py", content="完整的 Python 源码"),
    tool("run_pytest", "运行本题的完整测试并返回退出码、标准输出和标准错误。", target="test_solution.py 或 ."),
]


def check_algorithm(source):
    """两个题目只需纯计算，运行前排除导入、外部调用及解释器内部属性。"""
    tree = ast.parse(source)
    safe_names = {"len", "range", "enumerate", "sorted", "min", "max", "sum", "list", "tuple", "int",
                  "bool", "abs", "reversed", "zip", "all", "any", "set", "dict", "float", "str"}
    safe_methods = {"append", "extend", "copy", "sort", "pop", "insert", "index", "count"}
    allowed = (ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Expr, ast.Name, ast.Constant,
               ast.Assign, ast.AugAssign, ast.AnnAssign, ast.If, ast.IfExp, ast.For, ast.While, ast.Return,
               ast.Break, ast.Continue, ast.Pass, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.Slice,
               ast.Subscript, ast.Call, ast.Attribute, ast.keyword, ast.ListComp, ast.comprehension,
               ast.Compare, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.operator, ast.unaryop, ast.boolop,
               ast.cmpop, ast.expr_context)
    for node in ast.walk(tree):
        if not isinstance(node, allowed) or (isinstance(node, ast.FunctionDef) and node.decorator_list):
            raise ValueError("题解仅支持无导入、无装饰器的纯算法函数。")
        if isinstance(node, ast.Name) and (node.id.startswith("__") or
                (node.id in vars(builtins) and node.id not in safe_names)):
            raise ValueError(f"纯算法练习不支持名称 {node.id}。")
        if isinstance(node, ast.Attribute) and node.attr not in safe_methods:
            raise ValueError(f"纯算法练习不支持属性 {node.attr}。")


@contextmanager
def workspace(task, keep=False):
    """复制一份新题目，退出或中断时按选项清理。"""
    if task not in TASKS:
        raise ValueError("未知的练习题目。")
    directory = Path(tempfile.mkdtemp(prefix=f"agent-router-{task}-"))
    try:
        shutil.copytree(TEMPLATES / task, directory, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        print(f"练习目录　{directory}")
        yield Sandbox(directory)
    finally:
        if keep:
            print(f"已保留现场　{directory}")
        else:
            shutil.rmtree(directory)


class Sandbox:
    """仅向模型开放本题的两个固定文件和完整测试。"""

    def __init__(self, root):
        self.root = Path(root).resolve()

    def _file(self, name):
        if not isinstance(name, str) or name not in {"solution.py", "test_solution.py", "./solution.py", "./test_solution.py"}:
            raise ValueError("路径必须是本题的 solution.py 或 test_solution.py。")
        path = (self.root / name).resolve(strict=True)
        if not path.is_relative_to(self.root) or not path.is_file():
            raise ValueError("路径超出练习目录或目标不是文件。")
        return path

    def read_file(self, path):
        return {"content": self._file(path).read_text(encoding="utf-8")}

    def write_file(self, path, content):
        destination = self._file(path)
        if destination != self.root / "solution.py":
            raise ValueError("测试文件为只读。")
        if not isinstance(content, str) or len(content) > 32_768:
            raise ValueError("源码必须是最多 32768 字符的文本。")
        destination.write_text(content, encoding="utf-8")
        return {"written_chars": len(content)}

    def run_pytest(self, target):
        test = self._file("test_solution.py" if target == "." else target)
        if test != self.root / "test_solution.py":
            raise ValueError("运行目标必须是本题的完整测试。")
        try:
            check_algorithm(self.read_file("solution.py")["content"])
        except (SyntaxError, ValueError, RecursionError) as exc:
            return {"returncode": 1, "stdout": "", "stderr": str(exc)}
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {"SYSTEMROOT", "SYSTEMDRIVE", "PROGRAMDATA", "WINDIR",
                                  "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL"}}
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        command = [sys.executable, "-I", "-B", "-X", "utf8", "-m", "pytest", "-q", "--tb=short", "--noconftest",
                   "-p", "no:cacheprovider", "-c", os.devnull, "--rootdir", str(self.root), "--", test.name]
        try:
            result = subprocess.run(command, cwd=self.root, env=env, timeout=12, capture_output=True,
                                    encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return {"returncode": 124, "stdout": "", "stderr": "测试超过 12 秒，已终止。"}
        return {"returncode": result.returncode, "stdout": result.stdout[-6000:], "stderr": result.stderr[-6000:]}


def request_turn(client, model, messages, headers, stream):
    """保留网关响应头，并按索引拼回流式工具名和参数片段。"""
    with client.chat.completions.with_streaming_response.create(
        model=model, messages=messages, tools=TOOLS, stream=stream, extra_headers=headers,
    ) as response:
        print("　".join(f"{label}={response.headers.get(key, '未知')}" for label, key in DIAGNOSTICS.items()))
        parsed = response.parse()
        if not stream:
            if not parsed.choices or parsed.choices[0].finish_reason not in {"stop", "tool_calls"}:
                raise ValueError("网关回复未正常结束，已放弃本步工具调用。")
            reply = parsed.choices[0].message
            return {"role": "assistant", "content": reply.content,
                    "tool_calls": [call.model_dump(exclude_none=True) for call in reply.tool_calls or []]}
        content, calls = [], {}
        finished = False
        for chunk in parsed:
            for choice in chunk.choices:
                if choice.index != 0:
                    continue
                if choice.finish_reason:
                    finished = choice.finish_reason in {"stop", "tool_calls"}
                if choice.delta.content:
                    content.append(choice.delta.content)
                for part in choice.delta.tool_calls or []:
                    call = calls.setdefault(part.index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    call["id"] += part.id or ""
                    if part.function:
                        call["function"]["name"] += part.function.name or ""
                        call["function"]["arguments"] += part.function.arguments or ""
        if not finished:
            raise ValueError("流式回复未正常结束，已放弃本步工具调用。")
        return {"role": "assistant", "content": "".join(content) or None, "tool_calls": [calls[k] for k in sorted(calls)]}


def run_agent(client, box, task, *, session_id=None, model="auto-router", force_profile=None,
              ablation=None, max_steps=10, stream=False):
    session_id = session_id or f"{task}-{uuid.uuid4().hex}"
    headers = {"X-Session-Id": session_id}
    if force_profile:
        headers["X-Force-Profile"] = force_profile
    if ablation:
        headers["X-Router-Ablation"] = ablation
    messages = [
        {"role": "system", "content": "你是编程练习助手。先读源码和测试，运行测试复现缺陷，再修复并验证。"
         "只写 solution.py，使用无导入的纯算法函数，不使用文件、进程和网络。每次使用实际工具。"},
        {"role": "user", "content": f"{TASKS[task]} 文件是 solution.py 和 test_solution.py。"},
    ]
    methods = {"read_file": box.read_file, "write_file": box.write_file, "run_pytest": box.run_pytest}
    print(f"会话　{session_id}")
    for step in range(1, max_steps + 1):
        print(f"第 {step}/{max_steps} 步")
        reply = request_turn(client, model, messages, headers, stream)
        calls = reply["tool_calls"]
        seen = set()
        for call in calls:
            fn = call.get("function")
            if (call.get("type") != "function" or not isinstance(call.get("id"), str) or not call["id"]
                    or call["id"] in seen or not isinstance(fn, dict) or not fn.get("name")
                    or not isinstance(fn.get("arguments"), str)):
                raise ValueError("网关返回了不完整或重复的工具调用，已中止本步。")
            seen.add(call["id"])
        if not calls:
            reply.pop("tool_calls")
        messages.append(reply)
        passed = False
        for call in calls:
            fn = call["function"]
            name = fn["name"]
            try:
                if name not in methods:
                    raise ValueError("未知工具。")
                args = json.loads(fn["arguments"])
                result = methods[name](**args)
                if name == "run_pytest":
                    passed = result["returncode"] == 0
                elif name == "write_file":
                    passed = False
                detail = f"退出码 {result['returncode']}" if name == "run_pytest" else f"{args['path']}，操作完成"
            except (KeyError, TypeError, ValueError, OSError) as exc:
                result = {"error": str(exc)}
                detail = f"失败，{exc}"
            print(f"工具　{name}　{detail}")
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False)})
        if passed:
            print("完整测试通过，任务完成。")
            return True
        if not calls:
            messages.append({"role": "user", "content": "还没有通过完整测试。请调用工具继续验证。"})
    print("已达到最大步数，任务未完成。")
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=TASKS, default="lower_bound")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    parser.add_argument("--model", default="auto-router")
    parser.add_argument("--session-id")
    parser.add_argument("--force-profile")
    parser.add_argument("--ablation")
    parser.add_argument("--max-steps", type=int, default=10)
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--keep-workspace", action="store_true")
    args = parser.parse_args(argv)
    if args.max_steps < 1:
        parser.error("最大步数必须是正整数。")
    try:
        with workspace(args.task, args.keep_workspace) as box, OpenAI(
            base_url=args.base_url, api_key="local-gateway", max_retries=0, timeout=60,
        ) as client:
            passed = run_agent(client, box, args.task, model=args.model, session_id=args.session_id,
                               force_profile=args.force_profile, ablation=args.ablation,
                               max_steps=args.max_steps, stream=args.stream)
        return 0 if passed else 1
    except (APIError, ValueError, OSError) as exc:
        print(f"演示中止　{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
