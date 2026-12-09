from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .config import settings

HARNESS = r'''
import importlib.util
import os
import sys

module_path, input_path, output_path = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("verified_translation", module_path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

with open(input_path, "r", encoding="utf-8", newline="") as handle:
    text = handle.read()
if hasattr(module, "process_text"):
    outputs = module.process_text(text)
else:
    outputs = [module.process_record(line) for line in text.splitlines()]
with open(output_path, "w", encoding="utf-8", newline="") as handle:
    handle.write("\n".join(str(line) for line in outputs))
    if outputs:
        handle.write("\n")
'''


def inspect_code(code: str) -> dict:
    violations: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {
            "ok": False,
            "syntax_error": f"{exc.msg} (line {exc.lineno})",
            "float_violations": [],
            "functions": [],
            "uses_decimal": False,
        }
    functions = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(
                {
                    "name": node.name,
                    "start": node.lineno,
                    "end": getattr(node, "end_lineno", node.lineno),
                }
            )
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            violations.append(f"float literal {node.value!r} at line {node.lineno}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "float":
            violations.append(f"float() at line {node.lineno}")
    uses_decimal = "Decimal" in code and any(
        isinstance(node, ast.ImportFrom) and node.module == "decimal"
        for node in ast.walk(tree)
    )
    return {
        "ok": not violations,
        "syntax_error": None,
        "float_violations": violations,
        "functions": functions,
        "uses_decimal": uses_decimal,
    }


def run_python_module(module_code: str, input_text: str, workdir: Path, label: str = "attempt") -> dict:
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    module_path = workdir / f"{label}.py"
    input_path = workdir / f"{label}_input.dat"
    output_path = workdir / f"{label}_output.dat"
    harness_path = workdir / f"{label}_harness.py"
    module_path.write_text(module_code, encoding="utf-8")
    input_path.write_text(input_text, encoding="utf-8", newline="")
    harness_path.write_text(HARNESS, encoding="utf-8")
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            [sys.executable, "-I", str(harness_path), str(module_path), str(input_path), str(output_path)],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=settings.python_timeout,
            env={
                **os.environ,
                "PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "returncode": None,
            "stdout": (exc.stdout or ""),
            "stderr": f"Python execution timed out after {settings.python_timeout}s",
            "output_text": "",
            "duration_ms": round((time.perf_counter() - started) * 1000),
            "module_path": str(module_path),
            "output_path": None,
        }
    duration = round((time.perf_counter() - started) * 1000)
    output_text = output_path.read_text(encoding="utf-8") if output_path.exists() else ""
    expected_lines = len(input_text.splitlines())
    actual_lines = len(output_text.splitlines())
    ok = completed.returncode == 0 and actual_lines == expected_lines
    error = None
    if completed.returncode != 0:
        error = (completed.stderr or completed.stdout or "Python process failed").strip()[-4000:]
    elif actual_lines != expected_lines:
        error = f"Python produced {actual_lines} records, expected {expected_lines}"
    return {
        "ok": ok,
        "returncode": completed.returncode,
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-4000:],
        "error": error,
        "output_text": output_text,
        "duration_ms": duration,
        "module_path": str(module_path),
        "output_path": str(output_path) if output_path.exists() else None,
    }


def inject_rounding_fault(code: str) -> tuple[str, str | None]:
    """Inject the classic plausible-but-wrong banker's rounding mistake.

    This is deliberately explicit and shown in the UI. It guarantees at least
    one real failing record so the repair loop can be demonstrated end to end.
    """
    if "ROUND_HALF_UP" not in code:
        return code, None
    patched = code.replace(
        "from decimal import Decimal, ROUND_HALF_UP",
        "from decimal import Decimal, ROUND_HALF_UP, ROUND_HALF_EVEN",
        1,
    )
    patched = patched.replace("rounding=ROUND_HALF_UP", "rounding=ROUND_HALF_EVEN")
    if patched == code:
        return code, None
    return patched, (
        "Injected demo fault: explicit ROUND_HALF_UP was replaced with "
        "ROUND_HALF_EVEN (Python's banker's rounding) on money calculations."
    )
