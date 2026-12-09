from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.cobol_parser import parse_layouts
from app.comparator import build_verdicts, compare_outputs
from app.config import FIXTURE_DIR, SAMPLE_DIR, settings
from app.edge_cases import generate_edge_cases
from app.gemini import gemini
from app.pipeline import run_pipeline
from app.python_runtime import inject_rounding_fault, run_python_module
from app.store import store


def _cobol() -> str:
    return (SAMPLE_DIR / "interest_tax.cob").read_text(encoding="utf-8")


def _input() -> str:
    return (SAMPLE_DIR / "sample_input.dat").read_text(encoding="utf-8")


def _sample_cases() -> list[dict]:
    records = _input().splitlines()
    return [
        {
            "id": f"sample-{index:02d}",
            "label": f"Sample {index:02d}",
            "input_id": record[0:8].strip(),
            "source": "sample",
            "category": "seed",
        }
        for index, record in enumerate(records, start=1)
    ]


def test_layouts_match_the_cobol_pictures() -> None:
    layouts = parse_layouts(_cobol())
    assert layouts["input"]["size"] == 80
    assert layouts["output"]["size"] == 90
    input_fields = {field["normalized_name"]: field for field in layouts["input"]["fields"]}
    output_fields = {field["normalized_name"]: field for field in layouts["output"]["fields"]}
    assert input_fields["principal"]["decimals"] == 2
    assert input_fields["rate"]["decimals"] == 4
    assert input_fields["start_date"]["size"] == 8
    assert output_fields["interest"]["offset"] == 41
    assert output_fields["net"]["offset"] == 63
    assert output_fields["maturity"]["offset"] == 74


def test_edge_cases_cover_rounding_dates_and_bounds() -> None:
    edges = generate_edge_cases(_cobol(), _input())
    cases = {case["id"]: case for case in edges["edge_cases"]}
    assert len(cases) == 18
    assert cases["edge-half-cent-interest"]["record"][28:37] == "000010000"
    assert cases["edge-half-cent-interest"]["record"][37:44] == "0000600"
    assert cases["edge-half-cent-interest"]["record"][47:55] == "20240115"
    assert cases["edge-invalid-date"]["record"][47:55] == "20241301"
    assert cases["edge-max-principal"]["record"][44:47] == "360"
    # The sample seed records are retained ahead of the generated edges.
    assert len(edges["sample_cases"]) == 16
    assert len(edges["all_cases"]) == 34


def test_translation_matches_cobol_bytes_on_the_sample() -> None:
    cases = _sample_cases()
    expected = (SAMPLE_DIR / "sample_output.dat").read_text(encoding="utf-8")
    module = (FIXTURE_DIR / "translation.py").read_text(encoding="utf-8")
    workdir = Path("runs") / "_pytest_python"
    result = run_python_module(module, _input(), workdir, "fixture")
    assert result["ok"], result.get("error")
    comparison = compare_outputs(
        expected,
        result["output_text"],
        cases,
        parse_layouts(_cobol())["output"],
        gemini.fixture_functions,
        gemini.fixture_rules,
    )
    assert comparison["summary"]["field_mismatches"] == 0
    assert comparison["summary"]["records_matched"] == len(cases)


def test_injected_rounding_fault_is_detected() -> None:
    cases = _sample_cases()
    expected = (SAMPLE_DIR / "sample_output.dat").read_text(encoding="utf-8")
    module = (FIXTURE_DIR / "translation.py").read_text(encoding="utf-8")
    faulty, note = inject_rounding_fault(module)
    assert note and faulty != module
    workdir = Path("runs") / "_pytest_fault"
    result = run_python_module(faulty, _input(), workdir, "faulty")
    assert result["ok"], result.get("error")
    comparison = compare_outputs(
        expected,
        result["output_text"],
        cases,
        parse_layouts(_cobol())["output"],
        gemini.fixture_functions,
        gemini.fixture_rules,
    )
    assert comparison["summary"]["field_mismatches"] > 0
    fields = {item["field"] for item in comparison["mismatches"]}
    assert "interest" in fields or "tax" in fields
    verdicts, overall = build_verdicts(gemini.fixture_functions, comparison, cases)
    assert overall["failed"] >= 1
    assert any(item["verdict"] == "Failed" for item in verdicts)


def test_offline_fixture_rules_and_translation_are_line_tagged() -> None:
    rules = gemini.extract_rules(_cobol(), "interest_tax.cob", is_sample=True)["data"]
    assert len(rules["rules"]) == 6
    assert all(len(rule["cobol_lines"]) == 2 for rule in rules["rules"])
    translation = gemini.translate(
        _cobol(),
        "interest_tax.cob",
        rules,
        parse_layouts(_cobol()),
        is_sample=True,
    )["data"]
    assert "process_record" in translation["module_code"]
    assert "ROUND_HALF_UP" in translation["module_code"]
    assert translation["functions"]


def test_pipeline_repairs_the_injected_fault_end_to_end() -> None:
    settings.step_delay_ms = 0
    run_id = "pytest_pipeline"
    state = store.create(
        run_id,
        (SAMPLE_DIR / "interest_tax.cob").read_bytes(),
        (SAMPLE_DIR / "sample_input.dat").read_bytes(),
        "interest_tax.cob",
        "sample_input.dat",
    )
    state["config"]["inject_mismatch"] = True
    store.save(state)
    run_pipeline(run_id)
    final = store.get(run_id)
    assert final is not None
    assert final["status"] == "complete", final.get("error")
    assert len(final["test_cases"]) == 34
    assert len(final["attempts"]) == 2
    assert final["attempts"][0]["field_mismatches"] > 0
    assert final["attempts"][-1]["field_mismatches"] == 0
    assert final["overall"]["repair_cycles"] == 1
    assert final["overall"]["verified"] == 6
    assert final["overall"]["untested"] == 1
    assert final["overall"]["verdict"] == "Verified"
    assert any(item["name"] == "calculate_late_penalty" and item["verdict"] == "Untested" for item in final["verdicts"])
    assert final["baseline"] is not None
    assert final["baseline"]["summary"]["field_mismatches"] > 0
    eval_path = store.directory(run_id) / "eval.json"
    assert eval_path.exists()
    record = json.loads(eval_path.read_text(encoding="utf-8"))
    assert record["verified"]["summary"]["field_mismatches"] == 0
    assert record["baseline"]["verdict"] == "Fail"
