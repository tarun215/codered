from __future__ import annotations

import ast
import hashlib
import json
import os
import random
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import CACHE_DIR, FIXTURE_DIR, SAMPLE_DIR, settings


class GeminiError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, attempts: int = 0, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.attempts = attempts
        self.retryable = retryable

    def as_dict(self) -> dict:
        return {
            "message": str(self),
            "status": self.status,
            "attempts": self.attempts,
            "retryable": self.retryable,
            "kind": "gemini_api",
        }


RULES_SYSTEM = """You are a senior COBOL auditor. Extract only observable business rules
from the supplied module. Every rule must cite exact 1-based COBOL line numbers.
Do not invent behavior. Return JSON only."""

TRANSLATE_SYSTEM = """You are an audit-grade COBOL-to-Python translator. Preserve
fixed-width parsing, decimal scaling, rounding, date semantics and error-row behavior.
Use Python's decimal.Decimal exclusively for money and rates. Never use float or binary
floating-point arithmetic. Every function must carry a docstring naming its source COBOL
line range. Return JSON only."""

REPAIR_SYSTEM = """You repair a COBOL-to-Python translation after behavioral mismatches.
Use the failing records as the oracle. Do not change semantics that are not implicated by
the evidence. Preserve fixed-width formats and use Decimal exclusively. Return JSON only."""

BASELINE_SYSTEM = """Translate the supplied COBOL into Python. Return only a complete,
runnable Python module in a fenced code block."""


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _sample_hash() -> str:
    return hashlib.sha256((SAMPLE_DIR / "interest_tax.cob").read_bytes()).hexdigest()


def _annotate_functions(code: str, metadata: list[dict]) -> list[dict]:
    spans: dict[str, tuple[int, int]] = {}
    try:
        tree = ast.parse(code)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                spans[node.name] = (node.lineno, getattr(node, "end_lineno", node.lineno))
    except SyntaxError:
        spans = {}
    annotated = []
    for item in metadata:
        entry = dict(item)
        span = spans.get(entry["name"])
        entry["python_lines"] = list(span) if span else []
        entry["kind"] = "business"
        annotated.append(entry)
    return annotated


def _strip_fences(text: str) -> str:
    value = text.strip()
    match = re.search(r"```(?:python)?\s*(.*?)```", value, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return value


def _json_payload(text: str) -> dict:
    value = _strip_fences(text)
    if value.startswith("{"):
        return json.loads(value)
    start = value.find("{")
    end = value.rfind("}")
    if start >= 0 and end > start:
        return json.loads(value[start : end + 1])
    raise ValueError("Gemini response did not contain a JSON object")


def _compile_check(code: str) -> list[str]:
    violations: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"Python syntax error: {exc.msg} (line {exc.lineno})"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            violations.append(f"float literal at line {node.lineno}: {node.value!r}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "float":
            violations.append(f"float() conversion at line {node.lineno}")
    if not any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "process_record" for node in ast.walk(tree)):
        violations.append("missing process_record(raw) entry point")
    if "Decimal" not in code:
        violations.append("decimal.Decimal was not used")
    return violations


class GeminiService:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.cache_path = CACHE_DIR / "gemini_cache.json"
        self.fixture_rules = _read_json(FIXTURE_DIR / "rules.json")
        self.fixture_functions = _read_json(FIXTURE_DIR / "functions.json")
        self.fixture_translation = (FIXTURE_DIR / "translation.py").read_text(encoding="utf-8")
        self.fixture_baseline = (FIXTURE_DIR / "baseline.py").read_text(encoding="utf-8")

    # -- diagnostics -----------------------------------------------------
    def status(self) -> dict:
        entries = self._all_cache_entries()
        return {
            "mode": "live" if settings.gemini_live else "offline-fixture",
            "model": settings.gemini_model,
            "configured": settings.gemini_live,
            "cache_entries": len(entries),
            "cache_path": str(self.cache_path),
            "fallback_enabled": settings.allow_demo_fallback,
        }

    # -- public API ------------------------------------------------------
    def extract_rules(self, cobol: str, source_name: str, is_sample: bool) -> dict:
        prompt = self._rules_prompt(cobol, source_name)
        result = self._call(
            "rules",
            prompt,
            fixture=self._rules_fixture(),
            is_sample=is_sample,
            system=RULES_SYSTEM,
        )
        data = result["data"]
        if not isinstance(data.get("rules"), list) or not data["rules"]:
            raise GeminiError("Gemini returned no business rules.")
        return result

    def translate(self, cobol: str, source_name: str, rules: dict, layouts: dict, is_sample: bool) -> dict:
        prompt = self._translate_prompt(cobol, source_name, rules, layouts)
        result = self._call(
            "translate",
            prompt,
            fixture=self._translation_fixture(),
            is_sample=is_sample,
            validator=self._validate_translation,
        )
        result["prompt"] = prompt
        return result

    def translate_baseline(self, cobol: str, source_name: str, is_sample: bool) -> dict:
        prompt = (
            f"{BASELINE_SYSTEM}\n\nFile: {source_name}\n\n"
            f"```cobol\n{cobol}\n```\n"
        )
        result = self._call(
            "baseline",
            prompt,
            fixture={
                "module_code": self.fixture_baseline,
                "functions": [],
                "summary": "Generic baseline prompt: float arithmetic and 30-day month approximation.",
            },
            is_sample=is_sample,
            system=BASELINE_SYSTEM,
            json_mode=False,
        )
        result["prompt"] = prompt
        return result

    def repair(
        self,
        cobol: str,
        current_code: str,
        mismatches: list[dict],
        rules: dict,
        functions: list[dict],
        is_sample: bool,
        attempt: int,
    ) -> dict:
        compact = [
            {
                "record": item.get("index"),
                "input_id": item.get("input_id"),
                "field": item.get("field"),
                "cobol": item.get("cobol_display"),
                "python": item.get("python_display"),
                "function": item.get("function"),
                "raw_cobol": item.get("cobol_raw"),
                "raw_python": item.get("python_raw"),
            }
            for item in mismatches[:24]
        ]
        prompt = self._repair_prompt(cobol, current_code, compact, rules)
        fixture = {
            "module_code": self.fixture_translation,
            "functions": self.fixture_functions,
            "change_summary": (
                "Replaced Python decimal context/banker's rounding with explicit "
                "ROUND_HALF_UP on interest and withholding tax; all failing records "
                "were cent ties."
            ),
        }
        result = self._call(
            f"repair-attempt-{attempt}",
            prompt,
            fixture=fixture,
            is_sample=is_sample,
            validator=self._validate_repair,
            system=REPAIR_SYSTEM,
        )
        result["prompt"] = prompt
        return result

    # -- prompts ---------------------------------------------------------
    @staticmethod
    def privacy_note() -> str:
        return (
            "PRIVACY: This demo sends only public/synthetic COBOL and synthetic input "
            "records to Gemini. Free-tier Gemini data may be used by Google to improve "
            "products. Do not use this prototype with proprietary source."
        )

    def _rules_prompt(self, cobol: str, source_name: str) -> str:
        return f"""{self.privacy_note()}

{RULES_SYSTEM}

Return this JSON shape:
{{
  "source_program": "...",
  "summary": "...",
  "rules": [
    {{
      "id": "R1",
      "title": "...",
      "description": "...",
      "cobol_lines": [start, end],
      "paragraph": "...",
      "affected_fields": ["..."],
      "python_function": "snake_case_name",
      "confidence": 0.0
    }}
  ]
}}

The COBOL is below. File: {source_name}
```cobol
{cobol}
```
"""

    def _translate_prompt(self, cobol: str, source_name: str, rules: dict, layouts: dict) -> str:
        rule_text = json.dumps(rules, indent=2)
        layout_text = json.dumps(layouts, indent=2)
        return f"""{self.privacy_note()}

{TRANSLATE_SYSTEM}

Hard requirements:
1. The module must expose `process_record(raw: str) -> str` and `process_text(text: str) -> list[str]`.
2. Use `decimal.Decimal` and explicit `ROUND_HALF_UP` for every cent rounding operation.
   Never use float, and never rely on the ambient Decimal context for a rounding decision.
3. Parse fixed-width fields by byte offsets, not by splitting on whitespace or commas.
4. Reproduce error rows exactly; some invalid paths retain computed intermediate values.
5. Each function docstring must tag the COBOL source lines, e.g. "COBOL lines 1200-1212".
6. Return only JSON with `module_code` and `functions` metadata:
{{
  "module_code": "complete Python source",
  "functions": [
    {{
      "name": "snake_case",
      "display_name": "Short label",
      "description": "...",
      "source_lines": [start, end],
      "rule_ids": ["R1"],
      "output_fields": ["interest"],
      "verdict_fields": ["interest"],
      "coverage": "all valid records"
    }}
  ],
  "translation_notes": ["..."]
}}

Extracted rules:
{rule_text}

COBOL record layouts:
{layout_text}

COBOL file {source_name}:
```cobol
{cobol}
```
"""

    def _repair_prompt(self, cobol: str, current_code: str, mismatches: list[dict], rules: dict) -> str:
        return f"""{self.privacy_note()}

{REPAIR_SYSTEM}

The COBOL is the oracle. These exact records diverged:
```json
{json.dumps(mismatches, indent=2)}
```

Extracted rules:
```json
{json.dumps(rules, indent=2)}
```

Current Python module:
```python
{current_code}
```

Return JSON:
{{
  "module_code": "full repaired Python source",
  "functions": [ ...same metadata shape as before... ],
  "change_summary": "one paragraph naming the root cause and fix"
}}

COBOL source for reference:
```cobol
{cobol}
```
"""

    # -- fixtures --------------------------------------------------------
    def _rules_fixture(self) -> dict:
        return self.fixture_rules

    def _translation_fixture(self) -> dict:
        return {
            "module_code": self.fixture_translation,
            "functions": self.fixture_functions,
            "translation_notes": [
                "All money and rates use Decimal.",
                "Interest and tax round explicitly with ROUND_HALF_UP.",
                "Month-end dates are clamped from the destination month's PIC-compatible calendar.",
            ],
        }

    # -- validation ------------------------------------------------------
    def _validate_translation(self, payload: dict) -> dict:
        code = payload.get("module_code", "")
        if not isinstance(code, str) or len(code) < 100:
            raise GeminiError("Gemini translation payload did not include module_code.")
        violations = _compile_check(code)
        if violations:
            raise GeminiError("Translation failed static safety checks: " + "; ".join(violations[:4]))
        payload["decimal_check"] = {"ok": True, "violations": []}
        payload["functions"] = _annotate_functions(code, payload.get("functions", self.fixture_functions))
        return payload

    def _validate_repair(self, payload: dict) -> dict:
        return self._validate_translation(payload)

    # -- execution / cache / retry --------------------------------------
    def _call(
        self,
        kind: str,
        prompt: str,
        *,
        fixture: dict | None,
        is_sample: bool,
        validator=None,
        system: str = TRANSLATE_SYSTEM,
        json_mode: bool = True,
    ) -> dict:
        if not is_sample and not settings.gemini_live:
            raise GeminiError(
                "Offline fixture mode is available only for the bundled synthetic sample. "
                "Set GEMINI_API_KEY to analyze an uploaded COBOL module."
            )
        key = self._cache_key(kind, prompt)
        cached = self._cache_get(key)
        if cached and not settings.force_cache_refresh:
            return {
                "data": cached["response"],
                "cache_hit": True,
                "origin": cached.get("origin", "cache"),
                "model": cached.get("model", settings.gemini_model),
                "attempts": [],
                "warning": None,
                "prompt": prompt,
                "cache_key": key,
            }

        if not settings.gemini_live:
            data = json.loads(json.dumps(fixture or {}))
            if validator:
                data = validator(data)
            self._cache_put(key, kind, prompt, data, origin="seeded-fixture")
            return {
                "data": data,
                "cache_hit": False,
                "origin": "seeded-fixture",
                "model": "offline-fixture",
                "attempts": [],
                "warning": None,
                "prompt": prompt,
                "cache_key": key,
            }

        attempts: list[dict] = []
        last_error: Exception | None = None
        for index in range(settings.gemini_max_retries):
            started = time.perf_counter()
            try:
                text = self._live_call(prompt, system=system, json_mode=json_mode)
                payload = _json_payload(text) if json_mode else {"module_code": _strip_fences(text)}
                if validator:
                    payload = validator(payload)
                self._cache_put(key, kind, prompt, payload, origin="gemini-live")
                attempts.append({"attempt": index + 1, "ok": True, "duration_ms": round((time.perf_counter() - started) * 1000)})
                return {
                    "data": payload,
                    "cache_hit": False,
                    "origin": "gemini-live",
                    "model": settings.gemini_model,
                    "attempts": attempts,
                    "warning": None,
                    "prompt": prompt,
                    "cache_key": key,
                }
            except Exception as exc:  # noqa: BLE001 - provider exceptions vary by SDK version
                last_error = exc
                status = self._error_status(exc)
                retryable = status in {429, 500, 502, 503, 504} or status is None
                attempts.append(
                    {
                        "attempt": index + 1,
                        "ok": False,
                        "status": status,
                        "error": str(exc)[:500],
                        "duration_ms": round((time.perf_counter() - started) * 1000),
                        "retryable": retryable,
                    }
                )
                if not retryable or index == settings.gemini_max_retries - 1:
                    break
                delay = min(8.0, settings.gemini_backoff_base * (2 ** index)) + random.uniform(0.0, 0.25)
                attempts[-1]["backoff_seconds"] = round(delay, 2)
                time.sleep(delay)

        status = self._error_status(last_error) if last_error else None
        message = f"Gemini request failed after {len(attempts)} attempt(s): {last_error}"
        if status == 429:
            message = (
                "Gemini free-tier rate limit (HTTP 429) persisted after bounded retries. "
                "Cached responses are preferred; add an API key with capacity or re-run later."
            )
        if fixture is not None and settings.allow_demo_fallback and is_sample:
            data = json.loads(json.dumps(fixture))
            if validator:
                data = validator(data)
            self._cache_put(key, kind, prompt, data, origin="fixture-after-api-failure")
            return {
                "data": data,
                "cache_hit": False,
                "origin": "fixture-after-api-failure",
                "model": settings.gemini_model,
                "attempts": attempts,
                "warning": (
                    f"{message} The bundled sample response was used so the demo can continue. "
                    "This run is explicitly marked degraded."
                ),
                "prompt": prompt,
                "cache_key": key,
            }
        raise GeminiError(message, status=status, attempts=len(attempts), retryable=True)

    def _live_call(self, prompt: str, *, system: str = TRANSLATE_SYSTEM, json_mode: bool = True) -> str:
        try:
            from google import genai
            from google.genai import types
        except Exception as exc:  # pragma: no cover - install-time issue
            raise GeminiError("google-genai is not installed. Run pip install -r requirements.txt.") from exc
        client = genai.Client(api_key=settings.gemini_api_key)
        config = types.GenerateContentConfig(
            temperature=0.1,
            system_instruction=system,
            response_mime_type="application/json" if json_mode else "text/plain",
        )
        response = client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=config,
        )
        text = getattr(response, "text", None)
        if not text:
            raise GeminiError("Gemini returned an empty response.")
        return text

    @staticmethod
    def _error_status(exc: Exception | None) -> int | None:
        if exc is None:
            return None
        for attribute in ("status_code", "code", "status"):
            value = getattr(exc, attribute, None)
            try:
                if value is not None:
                    return int(value)
            except (TypeError, ValueError):
                text = str(value)
                match = re.search(r"\b(429|5\d\d)\b", text)
                if match:
                    return int(match.group(1))
        match = re.search(r"\b(429|5\d\d)\b", str(exc))
        return int(match.group(1)) if match else None

    def _cache_key(self, kind: str, prompt: str) -> str:
        payload = f"{settings.gemini_model}|{kind}|{prompt}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def _all_cache_entries(self) -> dict:
        with self.lock:
            if not self.cache_path.exists():
                return {}
            try:
                return json.loads(self.cache_path.read_text(encoding="utf-8")).get("entries", {})
            except json.JSONDecodeError:
                return {}

    def _cache_get(self, key: str) -> dict | None:
        entries = self._all_cache_entries()
        return entries.get(key)

    def _cache_put(self, key: str, kind: str, prompt: str, response: dict, origin: str) -> None:
        with self.lock:
            entries = self._all_cache_entries()
            entries[key] = {
                "kind": kind,
                "model": settings.gemini_model,
                "origin": origin,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                "response": response,
            }
            temporary = self.cache_path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"version": 1, "entries": entries}, indent=2), encoding="utf-8")
            temporary.replace(self.cache_path)

    def sample_hash(self) -> str:
        return _sample_hash()


gemini = GeminiService()
