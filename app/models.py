from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field


STEP_DEFINITIONS = [
    {"id": "ingest", "label": "Ingest inputs"},
    {"id": "rules", "label": "Extract business rules"},
    {"id": "translate", "label": "Translate to Decimal Python"},
    {"id": "edges", "label": "Generate edge cases"},
    {"id": "execute", "label": "Run COBOL + Python"},
    {"id": "compare", "label": "Diff record by record"},
    {"id": "repair", "label": "Repair mismatches"},
    {"id": "verdict", "label": "Per-function verdict"},
    {"id": "audit", "label": "Log & evaluate"},
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_steps() -> list[dict]:
    return [
        {
            **definition,
            "status": "pending",
            "detail": "",
            "started_at": None,
            "ended_at": None,
            "duration_ms": None,
        }
        for definition in STEP_DEFINITIONS
    ]


def initial_state(run_id: str, cobol_name: str, input_name: str) -> dict:
    timestamp = now_iso()
    return {
        "id": run_id,
        "status": "queued",
        "phase": "queued",
        "progress": 0,
        "created_at": timestamp,
        "updated_at": timestamp,
        "error": None,
        "warning": None,
        "source": {
            "cobol_name": cobol_name,
            "input_name": input_name,
            "cobol_lines": 0,
            "input_records": 0,
            "cobol_hash": "",
            "input_hash": "",
        },
        "config": {
            "inject_mismatch": True,
            "max_repairs": 3,
            "model": "",
            "gemini_mode": "",
            "cobol_runtime": "",
        },
        "steps": new_steps(),
        "runtime": {},
        "gemini": {},
        "rules": [],
        "translation": {
            "module_code": "",
            "functions": [],
            "model": "",
            "cache_hit": False,
            "decimal_violations": [],
            "prompt_excerpt": "",
        },
        "edge_cases": {},
        "test_cases": [],
        "attempts": [],
        "comparison": None,
        "baseline": None,
        "evaluation": None,
        "verdicts": [],
        "overall": {
            "verdict": "Untested",
            "verified": 0,
            "failed": 0,
            "untested": 0,
            "total": 0,
            "records_compared": 0,
            "records_matched": 0,
            "field_mismatches": 0,
            "repair_cycles": 0,
        },
        "review": {
            "status": "pending",
            "reviewer": "",
            "notes": "",
            "decisions": {},
            "updated_at": None,
        },
        "privacy": "Only synthetic/open-source COBOL and sample records are sent to Gemini. Free-tier data may be used by Google.",
    }


class ReviewRequest(BaseModel):
    action: Literal["accept", "reject", "edit"]
    function_name: str | None = None
    edited_code: str | None = None
    reviewer: str = Field(default="Reviewer")
    notes: str = ""


class CreateRunResponse(BaseModel):
    id: str
    status: str
