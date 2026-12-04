"""
A sandboxed calculator: drop odds, expected values, frame and breakpoint maths, small Monte Carlo sims.

The code is a tiny Python subset, checked node by node before it runs: numbers, strings, lists, dicts,
arithmetic, comparisons, assignments, if/for/while, comprehensions, print, and a fixed set of maths and random
functions. No imports, no attributes other than list/dict/set/string methods, no names starting with '_', no def/class/lambda/with/try. It runs in a
separate Python process with a CPU limit (5 s), a memory limit (256 MB) and capped output, so a runaway loop or
a huge number only ends that run.

run(code) is what the tool calls; `python -I calc.py` with the code on stdin is the sandboxed child.
"""

from __future__ import annotations

import ast
import json
import math
import os
import random
import statistics
import subprocess
import sys

CPU_SECONDS = 5
MEMORY_BYTES = 256 * 1024 * 1024
MAX_OUTPUT = 6000
MAX_CODE = 6000

ALLOWED_NODES = (
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.AnnAssign, ast.If, ast.For, ast.While, ast.Break,
    ast.Continue, ast.Pass, ast.Name, ast.Load, ast.Store, ast.Del, ast.Constant, ast.List, ast.Tuple, ast.Dict,
    ast.Set, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call, ast.keyword, ast.Subscript,
    ast.Slice, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.comprehension, ast.Starred,
    ast.JoinedStr, ast.FormattedValue, ast.Delete, ast.Attribute,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd, ast.Not, ast.Invert,
    ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift,
    ast.And, ast.Or, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.Is, ast.IsNot,
)

# Methods of lists, dicts, sets and strings; no other attribute can be read (and no module is in reach).
METHODS = {
    "append", "extend", "pop", "insert", "remove", "index", "count", "sort", "reverse", "clear", "copy",
    "keys", "values", "items", "get", "update", "setdefault", "add", "discard", "union", "intersection",
    "difference", "split", "join", "strip", "lower", "upper", "replace", "startswith", "endswith",
    "ljust", "rjust", "center", "zfill", "is_integer",
}

FUNCTIONS = {
    # builtins
    "abs": abs, "min": min, "max": max, "sum": sum, "round": round, "len": len, "range": range, "int": int,
    "float": float, "str": str, "bool": bool, "list": list, "dict": dict, "set": set, "tuple": tuple,
    "sorted": sorted, "reversed": reversed, "enumerate": enumerate, "zip": zip, "any": any, "all": all,
    "divmod": divmod, "pow": pow, "print": print, "format": format,
    # maths
    "sqrt": math.sqrt, "exp": math.exp, "log": math.log, "log10": math.log10, "log2": math.log2,
    "floor": math.floor, "ceil": math.ceil, "comb": math.comb, "perm": math.perm, "factorial": math.factorial,
    "gcd": math.gcd, "lcm": math.lcm, "prod": math.prod, "fsum": math.fsum, "isclose": math.isclose,
    "pi": math.pi, "e": math.e, "inf": math.inf,
    "mean": statistics.mean, "median": statistics.median, "stdev": statistics.pstdev,
    # randomness, for sims
    "random": random.random, "randint": random.randint, "uniform": random.uniform, "choice": random.choice,
    "choices": random.choices, "shuffle": random.shuffle, "sample": random.sample, "seed": random.seed,
}


def check(code: str) -> ast.Module:
    if len(code) > MAX_CODE:
        raise ValueError(f"That's too long ({len(code)} characters, the limit is {MAX_CODE}).")
    tree = ast.parse(code, mode="exec")
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED_NODES):
            raise ValueError(f"{type(node).__name__} isn't allowed in the calculator.")
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise ValueError("Names can't start with '_'.")
        if isinstance(node, ast.Attribute) and node.attr not in METHODS:
            raise ValueError(f"'.{node.attr}' isn't allowed; only list, dict, set and string methods are.")
        if isinstance(node, ast.Call) and not isinstance(node.func, (ast.Name, ast.Attribute)):
            raise ValueError("Only plain calls like sqrt(x) or xs.append(1) are allowed.")
        if isinstance(node, ast.Constant) and isinstance(node.value, (bytes,)):
            raise ValueError("Bytes aren't allowed.")
    return tree


def _child() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    sys.set_int_max_str_digits(5000)
    code = sys.stdin.read()
    out: list[str] = []

    def _print(*args, sep=" ", end="\n"):
        out.append(sep.join(str(a) for a in args) + end)
        if sum(map(len, out)) > MAX_OUTPUT:
            raise OverflowError("output limit")

    env = dict(FUNCTIONS, print=_print)
    try:
        tree = check(code)
        last = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last = ast.Expression(tree.body.pop().value)
        exec(compile(tree, "<calc>", "exec"), {"__builtins__": {}}, env)
        if last is not None:
            v = eval(compile(last, "<calc>", "eval"), {"__builtins__": {}}, env)
            if v is not None:
                out.append(repr(v) + "\n")
        result = {"ok": True, "output": "".join(out)}
    except OverflowError as e:
        result = {"ok": "output limit" in str(e), "output": "".join(out)[:MAX_OUTPUT], "error": None if "output limit" in str(e) else f"OverflowError: {e}", "truncated": True}
    except MemoryError:
        result = {"ok": False, "output": "".join(out), "error": "Ran out of memory (256 MB limit)."}
    except Exception as e:  # the user's code failing is the expected case here
        result = {"ok": False, "output": "".join(out), "error": f"{type(e).__name__}: {e}"}
    sys.stdout.write(json.dumps(result))


def run(code: str) -> str:
    """Run the code in the sandbox and return what to say: printed output, the last expression's value, or the
    error."""
    try:
        check(code)
    except (SyntaxError, ValueError) as e:
        return f"Not run: {e}"
    env = {"PATH": "/usr/bin:/bin", "PYTHONHASHSEED": "0"}
    try:
        p = subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], input=code, capture_output=True,
                           text=True, timeout=CPU_SECONDS + 5, env=env, cwd="/")
    except subprocess.TimeoutExpired:
        return f"Stopped: it ran past the {CPU_SECONDS} s limit."
    if p.returncode != 0 and not p.stdout:
        return f"Stopped: it hit the {CPU_SECONDS} s CPU or memory limit." if p.returncode < 0 or "MemoryError" in p.stderr else f"Failed: {p.stderr.strip()[-400:]}"
    try:
        r = json.loads(p.stdout)
    except ValueError:
        return "Failed: the calculator gave no result."
    text = r.get("output", "").rstrip()[:MAX_OUTPUT]
    if r.get("truncated"):
        text += "\n[output cut at the limit]"
    if r.get("error"):
        return (text + "\n" if text else "") + f"Error: {r['error']}"
    return text or "(no output: print something or end with an expression)"


if __name__ == "__main__":
    _child()
