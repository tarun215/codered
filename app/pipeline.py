from __future__ import annotations

import ast
import hashlib
import json
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from .cobol_parser import layouts_or_defaults, parse_output_record
from .cobol_runtime import cobol_runtime
from .comparator import build_verdicts, compare_outputs
from .config import EVAL_DIR, SAMPLE_DIR, settings
from .edge_cases import generate_edge_cases
from .gemini import GeminiError, gemini
from .models import now_iso
from .python_runtime import inject_rounding_fault, inspect_code, run_python_module
from .store import store


def _sleep() -> None:
    delay = settings.step_delay_ms / 1000.0
    if delay > 0:
        time.sleep(delay)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _find_step(state: dict, step_id: str) -> dict:
    for step in state["steps"]:
        if step["id"] == step_id:
            return step
    raise KeyError(step_id)


def _set_step(state: dict, step_id: str, status: str, detail: str = "") -> None:
    step = _find_step(state, step_id)
    step["status"] = status
    step["detail"] = detail or step.get("detail", "")
    if status == "running":
        step["started_at"] = step.get("started_at") or now_iso()
    if status in {"done", "error", "skipped"}:
        step["ended_at"] = now_iso()
        if step.get("started_at"):
            try:
                start = datetime.fromisoformat(step["started_at"])
                end = datetime.fromisoformat(step["ended_at"])
                step["duration_ms"] = round((end - start).total_seconds() * 1000)
            except ValueError:
                pass
    completed = sum(1 for item in state["steps"] if item["status"] in {"done", "skipped"})
    state["progress"] = round((completed / len(state["steps"])) * 100)
    state["phase"] = step_id
    store.save(state)


def _update_gemini_meta(state: dict, kind: str, result: dict, prompt_path: str | None = None) -> None:
    meta = state.setdefault("gemini", {})
    meta.setdefault("calls", []).append(
        {
            "kind": kind,
            "origin": result.get("origin"),
            "cache_hit": result.get("cache_hit", False),
            "model": result.get("model"),
            "attempts": result.get("attempts", []),
            "warning": result.get("warning"),
            "prompt_file": prompt_path,
            "cache_key": result.get("cache_key"),
        }
    )
    if result.get("warning"):
        existing = state.get("warning") or ""
        if result["warning"] not in existing:
            state["warning"] = (existing + " " + result["warning"]).strip()


def _summary_only(comparison: dict) -> dict:
    return {"summary": comparison["summary"], "mismatches": comparison["mismatches"][:60]}


def _attempt_record(
    number: int,
    kind: str,
    result: dict,
    comparison: dict,
    translation_origin: str,
    cache_hit: bool,
    fault_note: str | None,
    change_summary: str = "",
) -> dict:
    return {
        "number": number,
        "kind": kind,
        "python_ok": result.get("ok", False),
        "python_error": result.get("error"),
        "duration_ms": result.get("duration_ms"),
        "origin": translation_origin,
        "cache_hit": cache_hit,
        "fault_injected": bool(fault_note),
        "fault_note": fault_note,
        "change_summary": change_summary,
        "comparison": _summary_only(comparison),
        "matched_records": comparison["summary"]["records_matched"],
        "mismatched_records": comparison["summary"]["records_mismatched"],
        "field_mismatches": comparison["summary"]["field_mismatches"],
        "created_at": now_iso(),
    }


def _write_attempt_module(run_id: str, label: str, code: str, prompt: str | None, response: dict | None) -> str:
    filename = f"translated_{label}.py"
    store.write_artifact(run_id, filename, code)
    if prompt is not None:
        store.write_artifact(run_id, f"prompts/{label}.txt", prompt)
    if response is not None:
        store.write_artifact(run_id, f"responses/{label}.json", json.dumps(response, indent=2))
    return filename


def _install_functions(code: str, metadata: list[dict]) -> list[dict]:
    spans: dict[str, tuple[int, int]] = {}
    try:
        tree = ast.parse(code)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                spans[node.name] = (node.lineno, getattr(node, "end_lineno", node.lineno))
    except SyntaxError:
        pass
    annotated = []
    for item in metadata:
        entry = dict(item)
        span = spans.get(entry["name"])
        entry["python_lines"] = list(span) if span else []
        entry.setdefault("output_fields", [])
        entry.setdefault("verdict_fields", entry["output_fields"])
        annotated.append(entry)
    return annotated


def _full_output_layout(layouts: dict) -> dict:
    return layouts.get("output") or {
        "name": "output",
        "size": 90,
        "fields": [],
    }


def _run_and_compare(
    state: dict,
    code: str,
    label: str,
    workdir: Path,
    input_text: str,
    cobol_text: str,
    layouts: dict,
    functions: list[dict],
    rules: dict,
    prompt: str | None = None,
    response: dict | None = None,
) -> tuple[dict, dict, dict]:
    run_id = state["id"]
    filename = _write_attempt_module(run_id, label, code, prompt, response)
    result = run_python_module(code, input_text, workdir, label)
    if not result.get("ok"):
        raise RuntimeError(f"Python attempt {label} failed: {result.get('error') or result.get('stderr')}")
    comparison = compare_outputs(
        cobol_text,
        result["output_text"],
        state["test_cases"],
        _full_output_layout(layouts),
        functions,
        rules,
    )
    store.write_artifact(run_id, f"python_output_{label}.txt", result["output_text"])
    return result, comparison, {"module_file": filename, **{k: v for k, v in result.items() if k != "output_text"}}


def _append_eval_log(record: dict) -> Path:
    path = EVAL_DIR / "runs.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def run_pipeline(run_id: str) -> None:
    state = store.get(run_id)
    if state is None:
        return
    state["status"] = "running"
    state["error"] = None
    state["started_at"] = now_iso()
    store.save(state)
    workdir = store.directory(run_id)
    try:
        # 1. ingest -------------------------------------------------------
        _set_step(state, "ingest", "running", "Hashing and parsing uploaded artifacts")
        source_path = workdir / "input.cob"
        input_path = workdir / "input.dat"
        cobol_bytes = source_path.read_bytes()
        input_bytes = input_path.read_bytes()
        if not cobol_bytes.strip() or not input_bytes.strip():
            raise ValueError("Both a COBOL module and a sample input file are required.")
        if len(cobol_bytes) > 2_000_000 or len(input_bytes) > 5_000_000:
            raise ValueError("Uploaded files exceed the prototype's size limit (2 MB COBOL / 5 MB input).")
        try:
            cobol = cobol_bytes.decode("utf-8")
        except UnicodeDecodeError:
            cobol = cobol_bytes.decode("latin-1")
        try:
            input_text = input_bytes.decode("utf-8")
        except UnicodeDecodeError:
            input_text = input_bytes.decode("latin-1")
        layouts = layouts_or_defaults(cobol)
        sample_hash = gemini.sample_hash()
        cobol_hash = _sha(cobol_bytes)
        is_sample = cobol_hash == sample_hash
        state["source"].update(
            {
                "cobol_lines": len(cobol.splitlines()),
                "input_records": len(input_text.splitlines()),
                "cobol_hash": cobol_hash[:16],
                "input_hash": _sha(input_bytes)[:16],
                "is_sample": is_sample,
                "output_layout": layouts["output"],
                "input_layout": layouts["input"],
            }
        )
        state["config"].update(
            {
                "max_repairs": settings.max_repairs,
                "model": settings.gemini_model,
                "gemini_mode": "live" if settings.gemini_live else "offline-fixture",
                "cobol_runtime": cobol_runtime.select(),
            }
        )
        state["runtime"] = cobol_runtime.status()
        if state["runtime"].get("warning"):
            state["warning"] = state["runtime"]["warning"]
        _set_step(state, "ingest", "done", f"{len(input_text.splitlines())} records · {len(cobol.splitlines())} COBOL lines")
        _sleep()

        # 2. rule extraction ---------------------------------------------
        _set_step(state, "rules", "running", "Gemini is mapping paragraphs to business rules")
        rules_result = gemini.extract_rules(cobol, state["source"]["cobol_name"], is_sample)
        rules = rules_result["data"]
        state["rules"] = rules.get("rules", [])
        store.write_artifact(run_id, "rules.json", json.dumps(rules, indent=2))
        if rules_result.get("prompt"):
            store.write_artifact(run_id, "prompts/rules.txt", rules_result["prompt"])
        _update_gemini_meta(state, "rules", rules_result, "prompts/rules.txt")
        _set_step(state, "rules", "done", f"{len(state['rules'])} rules linked to exact COBOL lines")
        _sleep()

        # 3. translation --------------------------------------------------
        _set_step(state, "translate", "running", "Translating with Decimal-only constraints")
        translation_result = gemini.translate(cobol, state["source"]["cobol_name"], rules, layouts, is_sample)
        translation = translation_result["data"]
        code = translation["module_code"]
        functions = translation.get("functions") or []
        functions = _install_functions(code, functions)
        inspection = inspect_code(code)
        state["translation"] = {
            "module_code": code,
            "functions": functions,
            "model": translation_result.get("model"),
            "origin": translation_result.get("origin"),
            "cache_hit": translation_result.get("cache_hit", False),
            "decimal_check": inspection,
            "translation_notes": translation.get("translation_notes", []),
            "prompt_excerpt": "(see prompts/translate.txt)",
        }
        store.write_artifact(run_id, "prompts/translate.txt", translation_result.get("prompt", ""))
        store.write_artifact(run_id, "responses/translate.json", json.dumps(translation, indent=2))
        _update_gemini_meta(state, "translate", translation_result, "prompts/translate.txt")
        _set_step(
            state,
            "translate",
            "done",
            f"{len(functions)} tagged functions · Decimal checks {'passed' if inspection['ok'] else 'failed'}",
        )
        _sleep()

        # 4. edge cases ----------------------------------------------------
        _set_step(state, "edges", "running", "Deriving boundary records from PIC clauses")
        edges = generate_edge_cases(cobol, input_text)
        all_cases = edges["all_cases"]
        all_input_text = "\n".join(case["record"] for case in all_cases) + "\n"
        edge_input_path = workdir / "all_input.dat"
        edge_input_path.write_text(all_input_text, encoding="utf-8", newline="")
        state["test_cases"] = all_cases
        state["edge_cases"] = {
            "summary": edges["summary"],
            "edge_count": edges["edge_count"],
            "sample_count": len(edges["sample_cases"]),
            "layouts": edges["layouts"],
        }
        store.write_artifact(run_id, "edge_cases.json", json.dumps(edges["edge_cases"], indent=2))
        store.write_artifact(run_id, "all_input.dat", all_input_text)
        _set_step(
            state,
            "edges",
            "done",
            f"{edges['edge_count']} edge records + {len(edges['sample_cases'])} samples = {len(all_cases)} total",
        )
        _sleep()

        # 5. run COBOL -----------------------------------------------------
        _set_step(state, "execute", "running", "Executing original COBOL via GnuCOBOL")
        cobol_output_path = workdir / "cobol_output.txt"
        cobol_result = cobol_runtime.run(source_path, edge_input_path, cobol_output_path, workdir)
        state["runtime"].update(
            {
                "actual": cobol_result.get("runtime"),
                "label": cobol_result.get("label"),
                "duration_ms": cobol_result.get("duration_ms"),
                "version": cobol_result.get("version"),
                "stdout": cobol_result.get("stdout", "")[-1200:],
                "stderr": cobol_result.get("stderr", "")[-1200:],
                "ok": cobol_result.get("ok"),
            }
        )
        if cobol_result.get("warning"):
            state["warning"] = ((state.get("warning") or "") + " " + cobol_result["warning"]).strip()
        if not cobol_result.get("ok"):
            raise RuntimeError(
                "COBOL execution failed: "
                + (cobol_result.get("stderr") or cobol_result.get("compile_stderr") or "unknown error")
            )
        cobol_text = cobol_result["output_text"]
        cobol_records = len(cobol_text.splitlines())
        if cobol_records != len(all_cases):
            raise RuntimeError(f"COBOL emitted {cobol_records} records for {len(all_cases)} inputs.")
        store.write_artifact(run_id, "cobol_output.txt", cobol_text)
        _set_step(state, "execute", "done", f"{cobol_records} records from {state['runtime']['label']}")

        # 6. initial Python + compare -------------------------------------
        _set_step(state, "compare", "running", "Running translated Python on the identical records")
        initial_code = code
        fault_note = None
        if state["config"].get("inject_mismatch", True):
            initial_code, fault_note = inject_rounding_fault(initial_code)
            if fault_note:
                store.append_event(run_id, "demo.fault_injected", {"note": fault_note})
            else:
                state["warning"] = (
                    (state.get("warning") or "")
                    + " Demo fault injector found no ROUND_HALF_UP call to replace; repair may be skipped."
                ).strip()
        py_result, comparison, py_meta = _run_and_compare(
            state,
            initial_code,
            "attempt0",
            workdir,
            all_input_text,
            cobol_text,
            layouts,
            functions,
            rules,
            translation_result.get("prompt"),
            translation_result,
        )
        attempts = [
            _attempt_record(
                0,
                "initial",
                py_result,
                comparison,
                translation_result.get("origin", ""),
                translation_result.get("cache_hit", False),
                fault_note,
            )
        ]
        state["attempts"] = attempts
        state["comparison"] = comparison
        _set_step(
            state,
            "compare",
            "done",
            f"{comparison['summary']['field_mismatches']} field mismatches in "
            f"{comparison['summary']['records_mismatched']} records",
        )
        _sleep()

        # 7. bounded repair loop -----------------------------------------
        current_code = initial_code
        current_comparison = comparison
        repair_cycles = 0
        if current_comparison["summary"]["field_mismatches"] > 0:
            _set_step(state, "repair", "running", "Feeding failing records back to Gemini")
            for attempt_number in range(1, settings.max_repairs + 1):
                repair_cycles = attempt_number
                repair_result = gemini.repair(
                    cobol,
                    current_code,
                    current_comparison["mismatches"],
                    rules,
                    functions,
                    is_sample,
                    attempt_number,
                )
                repaired = repair_result["data"]
                repaired_code = repaired["module_code"]
                repaired_functions = _install_functions(repaired_code, repaired.get("functions") or functions)
                repair_meta = _write_attempt_module(
                    run_id,
                    f"repair{attempt_number}",
                    repaired_code,
                    repair_result.get("prompt"),
                    repaired,
                )
                _update_gemini_meta(state, f"repair-{attempt_number}", repair_result, f"prompts/repair{attempt_number}.txt")
                py_result, current_comparison, py_meta = _run_and_compare(
                    state,
                    repaired_code,
                    f"attempt{attempt_number}",
                    workdir,
                    all_input_text,
                    cobol_text,
                    layouts,
                    repaired_functions,
                    rules,
                )
                attempts.append(
                    _attempt_record(
                        attempt_number,
                        "repair",
                        py_result,
                        current_comparison,
                        repair_result.get("origin", ""),
                        repair_result.get("cache_hit", False),
                        None,
                        repaired.get("change_summary", ""),
                    )
                )
                state["attempts"] = attempts
                state["comparison"] = current_comparison
                state["translation"]["module_code"] = repaired_code
                state["translation"]["functions"] = repaired_functions
                state["translation"]["origin"] = repair_result.get("origin", "")
                state["translation"]["cache_hit"] = repair_result.get("cache_hit", False)
                functions = repaired_functions
                current_code = repaired_code
                if current_comparison["summary"]["field_mismatches"] == 0:
                    break
            if current_comparison["summary"]["field_mismatches"] == 0:
                _set_step(state, "repair", "done", f"Verified after {repair_cycles} repair cycle(s)")
            else:
                _set_step(
                    state,
                    "repair",
                    "done",
                    f"Repair cap reached with {current_comparison['summary']['field_mismatches']} field mismatches",
                )
        else:
            _set_step(state, "repair", "skipped", "No mismatches; repair not required")
        _sleep()

        # 8. verdicts ------------------------------------------------------
        _set_step(state, "verdict", "running", "Computing per-function pass/fail coverage")
        verdicts, overall = build_verdicts(functions, current_comparison, all_cases, state.get("review", {}).get("decisions"))
        overall["repair_cycles"] = repair_cycles
        state["verdicts"] = verdicts
        state["overall"] = overall
        store.write_artifact(run_id, "verdicts.json", json.dumps(verdicts, indent=2))
        _set_step(
            state,
            "verdict",
            "done",
            f"{overall['verified']} verified · {overall['failed']} failed · {overall['untested']} untested",
        )
        _sleep()

        # 9. audit / baseline evaluation ----------------------------------
        _set_step(state, "audit", "running", "Running generic-prompt baseline for the audit log")
        baseline_info = None
        try:
            baseline_result = gemini.translate_baseline(cobol, state["source"]["cobol_name"], is_sample)
            baseline_code = baseline_result["data"]["module_code"]
            if baseline_result.get("prompt"):
                store.write_artifact(run_id, "prompts/baseline.txt", baseline_result["prompt"])
            baseline_inspection = inspect_code(baseline_code)
            baseline_py = run_python_module(baseline_code, all_input_text, workdir, "baseline")
            if baseline_py.get("ok"):
                baseline_comparison = compare_outputs(
                    cobol_text,
                    baseline_py["output_text"],
                    all_cases,
                    _full_output_layout(layouts),
                    functions,
                    rules,
                )
                store.write_artifact(run_id, "baseline_output.txt", baseline_py["output_text"])
                baseline_info = {
                    "origin": baseline_result.get("origin"),
                    "cache_hit": baseline_result.get("cache_hit", False),
                    "model": baseline_result.get("model"),
                    "inspection": baseline_inspection,
                    "summary": baseline_comparison["summary"],
                    "verdict": "Pass" if baseline_comparison["summary"]["field_mismatches"] == 0 else "Fail",
                    "sample_mismatches": baseline_comparison["mismatches"][:12],
                }
                _update_gemini_meta(state, "baseline", baseline_result, "prompts/baseline.txt")
            else:
                baseline_info = {
                    "origin": baseline_result.get("origin"),
                    "inspection": baseline_inspection,
                    "error": baseline_py.get("error") or baseline_py.get("stderr"),
                    "verdict": "Fail",
                }
        except GeminiError as exc:
            baseline_info = {"error": str(exc), "verdict": "Unavailable"}
            state["warning"] = ((state.get("warning") or "") + " Baseline evaluation unavailable: " + str(exc)).strip()

        eval_record = {
            "run_id": run_id,
            "created_at": now_iso(),
            "model": settings.gemini_model,
            "gemini_mode": "live" if settings.gemini_live else "offline-fixture",
            "cobol_runtime": state["runtime"],
            "cobol_hash": state["source"]["cobol_hash"],
            "input_hash": state["source"]["input_hash"],
            "inject_mismatch": state["config"].get("inject_mismatch"),
            "baseline": baseline_info,
            "verified": {
                "verdicts": {item["name"]: item["verdict"] for item in verdicts},
                "summary": current_comparison["summary"],
                "repair_cycles": repair_cycles,
            },
            "prompt_profile": {
                "baseline": "Generic 'translate this COBOL' plus code-only output. No rule extraction, Decimal mandate or repair.",
                "verified": "Rules with source lines + Decimal-only translation + generated edge records + COBOL oracle + bounded repair.",
            },
        }
        state["baseline"] = baseline_info
        state["evaluation"] = {
            "baseline": baseline_info,
            "verified": {
                "records_matched": current_comparison["summary"]["records_matched"],
                "records_compared": current_comparison["summary"]["records_compared"],
                "field_pass_rate": current_comparison["summary"]["field_pass_rate"],
                "repair_cycles": repair_cycles,
            },
            "delta": (
                None
                if not baseline_info or "summary" not in baseline_info
                else current_comparison["summary"]["field_pass_rate"]
                - baseline_info["summary"]["field_pass_rate"]
            ),
            "log_path": "eval/runs.jsonl",
        }
        store.write_artifact(run_id, "eval.json", json.dumps(eval_record, indent=2))
        eval_path = _append_eval_log(eval_record)
        store.append_event(run_id, "evaluation.logged", {"path": str(eval_path)})
        _set_step(
            state,
            "audit",
            "done",
            "Baseline and verified runs logged with hashes and prompt profiles",
        )

        state["status"] = "complete"
        state["phase"] = "complete"
        state["progress"] = 100
        state["finished_at"] = now_iso()
        state["review"]["status"] = "pending"
        store.save(state)
        store.append_event(
            run_id,
            "run.completed",
            {
                "overall": overall,
                "runtime": state["runtime"].get("actual"),
                "repair_cycles": repair_cycles,
            },
        )
    except GeminiError as exc:
        state = store.get(run_id) or state
        state["status"] = "error"
        state["phase"] = "error"
        state["error"] = exc.as_dict()
        _mark_running_step_error(state)
        store.save(state)
        store.append_event(run_id, "run.error", exc.as_dict())
    except Exception as exc:  # noqa: BLE001
        state = store.get(run_id) or state
        state["status"] = "error"
        state["phase"] = "error"
        state["error"] = {
            "message": str(exc),
            "kind": "pipeline",
            "traceback": traceback.format_exc()[-5000:],
        }
        _mark_running_step_error(state)
        store.save(state)
        store.append_event(run_id, "run.error", {"message": str(exc), "traceback": traceback.format_exc()[-5000:]})


def _mark_running_step_error(state: dict) -> None:
    for step in state.get("steps", []):
        if step.get("status") == "running":
            step["status"] = "error"
            step["ended_at"] = now_iso()
            step["detail"] = (state.get("error") or {}).get("message", "Failed")


# -- human review ---------------------------------------------------------
def _replace_function(module_code: str, name: str, replacement: str) -> str:
    tree = ast.parse(module_code)
    target = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            target = node
            break
    if target is None:
        raise ValueError(f"Function {name} not found in translated module.")
    lines = module_code.splitlines()
    start = target.lineno - 1
    end = getattr(target, "end_lineno", target.lineno)
    replacement_lines = replacement.rstrip("\n").splitlines()
    updated = lines[:start] + replacement_lines + lines[end:]
    return "\n".join(updated) + "\n"


def apply_review(run_id: str, action: str, function_name: str | None, edited_code: str | None, reviewer: str, notes: str) -> dict:
    state = store.get(run_id)
    if state is None:
        raise KeyError(run_id)
    if state["status"] != "complete":
        raise ValueError("The run must be complete before human review.")
    functions = state["translation"]["functions"]
    if function_name:
        names = {item["name"] for item in functions}
        if function_name not in names:
            raise ValueError(f"Unknown function: {function_name}")
    if action == "edit":
        if not function_name or not edited_code:
            raise ValueError("Editing requires a function name and replacement source.")
        module = state["translation"]["module_code"]
        updated = _replace_function(module, function_name, edited_code)
        inspection = inspect_code(updated)
        if not inspection["ok"]:
            raise ValueError("Edited module failed static safety checks: " + "; ".join(inspection["float_violations"]))
        # Re-run against the already-captured COBOL oracle output.
        workdir = store.directory(run_id)
        input_text = (workdir / "all_input.dat").read_text(encoding="utf-8")
        cobol_text = (workdir / "cobol_output.txt").read_text(encoding="utf-8")
        result = run_python_module(updated, input_text, workdir, "review_edit")
        if not result.get("ok"):
            raise ValueError("Edited function failed to execute: " + (result.get("error") or ""))
        comparison = compare_outputs(
            cobol_text,
            result["output_text"],
            state["test_cases"],
            _full_output_layout({"output": state["source"].get("output_layout")}),
            functions,
            {"rules": state["rules"]},
        )
        state["translation"]["module_code"] = updated
        state["translation"]["decimal_check"] = inspection
        state["comparison"] = comparison
        store.write_artifact(run_id, "translated_review_edit.py", updated)
        store.write_artifact(run_id, "python_output_review_edit.txt", result["output_text"])
        store.append_event(run_id, "review.edited", {"function": function_name, "field_mismatches": comparison["summary"]["field_mismatches"]})

    decisions = state.get("review", {}).get("decisions", {})
    if function_name:
        decisions[function_name] = {
            "status": action if action != "edit" else "accepted-edited",
            "reviewer": reviewer,
            "notes": notes,
            "edited": action == "edit",
            "updated_at": now_iso(),
        }
    verdicts, overall = build_verdicts(
        state["translation"]["functions"],
        state["comparison"],
        state["test_cases"],
        decisions,
    )
    overall["repair_cycles"] = state["overall"].get("repair_cycles", 0)
    state["verdicts"] = verdicts
    state["overall"] = overall
    state["review"] = {
        "status": _review_status(decisions, state["translation"]["functions"]),
        "reviewer": reviewer,
        "notes": notes,
        "decisions": decisions,
        "updated_at": now_iso(),
    }
    store.save(state)
    store.append_event(run_id, "review.decision", {"action": action, "function": function_name, "reviewer": reviewer})
    return state


def _review_status(decisions: dict, functions: list[dict]) -> str:
    if not decisions:
        return "pending"
    decided = [decisions.get(item["name"], {}).get("status") for item in functions]
    if any(status == "reject" for status in decided):
        return "rejected"
    if all(status in {"accept", "accepted-edited"} for status in decided):
        return "accepted"
    return "in_review"
