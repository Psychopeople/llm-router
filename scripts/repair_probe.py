"""Optional pytest hooks in a disposable workspace. Never send source or values to the router."""

import ast
import hashlib
import marshal
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from workspace_evidence import MAX_BYTES, _git, fingerprint


def changed_lines(root, paths):
    """Only added/replaced executable lines of a tracked implementation can prove a link."""
    sources = {}
    names = [n for n in paths if n.endswith(".py") and not Path(n).name.startswith("test_")
             and not Path(n).name.endswith("_test.py") and Path(n).name != "conftest.py"
             and not {"test", "tests"}.intersection(Path(n).parts)]
    if len(names) > 32:
        return {}
    remaining = MAX_BYTES
    for name in names:
        data = _git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                    "--unified=0", "HEAD", "--", ":(literal)" + name)
        remaining -= len(data)
        if remaining < 0:
            return {}
        ranges = []
        for first, count in re.findall(rb"^@@ -[0-9,]+ \+([0-9]+)(?:,([0-9]+))? @@", data, re.M):
            start = int(first)
            if int(count or 1):
                ranges.append(range(start, start + int(count or 1)))
        if ranges:
            sources[str(Path(root, name).resolve())] = (name, ranges)
    return sources


def exception_operand(expr):
    """Recognize only the literal exception message access info.value.args[0]."""
    if not isinstance(expr, ast.Subscript):
        return None
    index = expr.slice
    if isinstance(index, ast.Index):  # Python 3.8 benchmark images
        index = index.value
    args = expr.value
    if (isinstance(index, ast.Constant) and index.value == 0
            and isinstance(args, ast.Attribute) and args.attr == "args"
            and isinstance(args.value, ast.Attribute) and args.value.attr == "value"
            and isinstance(args.value.value, ast.Name)):
        return args.value.value.id
    return None


def exception_assertion(tb, values):
    """Object identity alone is insufficient because Python interns some strings."""
    path = Path(tb.tb_frame.f_code.co_filename)
    if path.suffix != ".py" or not path.is_file() or path.stat().st_size > 1_048_576:
        return None
    with path.open("rb") as src:
        data = src.read(1_048_577)
    if len(data) > 1_048_576:
        return None
    assertions = [n for n in ast.walk(ast.parse(data)) if isinstance(n, ast.Assert)
                  and n.lineno == tb.tb_lineno]
    if len(assertions) != 1:
        return None
    expr = assertions[0].test
    if not (isinstance(expr, ast.Compare) and len(expr.ops) == 1 and isinstance(expr.ops[0], ast.Eq)):
        return None
    operands = (expr.left, expr.comparators[0])
    for side in (0, 1):
        name = exception_operand(operands[side])
        expected = operands[1 - side]
        if (name and isinstance(expected, ast.Constant) and expected.value == values[1 - side]):
            info = tb.tb_frame.f_locals.get(name)
            if type(info) is pytest.ExceptionInfo:
                error = info.value
                if len(error.args) == 1 and error.args[0] is values[side]:
                    return error
    return None


class RepairProbe:
    """Watch public targets only. For H3 use pytest's comparison and original exception traceback."""
    def __init__(self, record, paths):
        self.record = record
        self.targets = set(os.environ.get("ROUTER_REPAIR_TARGETS", "").split(","))
        self.conflicts = os.environ.get("ROUTER_PROBE_CONFLICTS") == "1"
        self.root = Path(os.environ["ROUTER_REPO"]).resolve()
        self.changed = set(paths)
        self.sources = changed_lines(self.root, paths)
        self.originals = {}
        self.touched = set()
        self.keys = {}
        self.comparison = None
        record.update(repair_links={}, assertion_conflicts=[])

    def original_test(self, item):
        """New or rewritten assertions must not authorize a change of effort."""
        try:
            path = Path(str(item.fspath)).resolve()
            name = path.relative_to(self.root).as_posix()
            if name in self.changed:
                return False
            if name not in self.originals:
                if len(self.originals) >= 256:
                    return False
                self.originals[name] = bool(_git(self.root, "ls-files", "-z", "--", ":(literal)" + name))
            return self.originals[name]
        except (OSError, AttributeError, ValueError, subprocess.SubprocessError):
            return False

    def link(self, code, lineno):
        source = self.sources.get(code.co_filename)
        if source and any(lineno in span for span in source[1]):
            # Avoid renewing an issue when another function in the file changes.
            if code not in self.keys:
                if len(self.keys) >= 256:
                    return None
                try:
                    body = marshal.dumps((code.co_code, code.co_consts, code.co_names, code.co_varnames), 2)
                except (ValueError, TypeError, RecursionError):
                    return None
                self.keys[code] = fingerprint([source[0], code.co_name, hashlib.sha256(body).hexdigest()])
            return self.keys[code]

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item):
        self.touched.clear()
        self.keys.clear()
        self.comparison = None
        remaining = 100_000

        def trace(frame, event, arg):
            nonlocal remaining
            if remaining <= 0 or frame.f_code.co_filename not in self.sources:
                return None
            remaining -= 1
            if event == "line":
                key = self.link(frame.f_code, frame.f_lineno)
                if key:
                    self.touched.add(key)
            return trace

        watch = (self.sources and fingerprint(item.nodeid)[:32] in self.targets
                 and sys.gettrace() is None and self.original_test(item))
        if watch:
            sys.settrace(trace)
        try:
            yield
        finally:
            if watch and sys.gettrace() is trace:
                sys.settrace(None)

    @pytest.hookimpl(tryfirst=True)
    def pytest_assertrepr_compare(self, config, op, left, right):
        if (self.conflicts and op == "==" and type(left) is str and type(right) is str
                and left != right and max(len(left), len(right)) <= 4096):
            self.comparison = (left, right)

    def _conflict(self, item, call):
        if not self.comparison or type(call.excinfo.value) is not AssertionError:
            return None
        tb = call.excinfo.value.__traceback__
        while tb and tb.tb_next:
            tb = tb.tb_next
        if (tb is None or not self.original_test(item)
                or Path(tb.tb_frame.f_code.co_filename).resolve() != Path(str(item.fspath)).resolve()):
            return None
        error = exception_assertion(tb, self.comparison)
        if error is None:
            return None
        origin = error.__traceback__
        while origin and origin.tb_next:
            origin = origin.tb_next
        if origin:
            return self.link(origin.tb_frame.f_code, origin.tb_lineno)
        return None

    def pytest_runtest_makereport(self, item, call):
        if call.when != "call" or call.excinfo is None:
            return
        try:
            key = self._conflict(item, call)
        except (AttributeError, ValueError, TypeError, AssertionError, SyntaxError, OSError, RecursionError):
            key = None
        if key:
            self.touched.add(key)
            self.record["assertion_conflicts"].append(item.nodeid)
        if self.touched:
            self.record["repair_links"][item.nodeid] = fingerprint(sorted(self.touched))


def attach(session, record, workspace):
    if not workspace["version"] or not workspace["paths"]:
        return
    try:
        session.config.pluginmanager.register(RepairProbe(record, workspace["paths"]))
    except (OSError, ValueError, subprocess.SubprocessError):
        # A missing diff is unknown. Preserve the underlying pytest result.
        pass
