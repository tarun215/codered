from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from .config import RUNS_DIR
from .models import initial_state, now_iso


class RunStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[str, dict] = {}
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        for path in RUNS_DIR.glob("*/run.json"):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
                self._cache[state["id"]] = state
            except Exception:
                continue
        self._loaded = True

    def create(self, run_id: str, cobol_bytes: bytes, input_bytes: bytes, cobol_name: str, input_name: str) -> dict:
        with self._lock:
            run_dir = RUNS_DIR / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "input.cob").write_bytes(cobol_bytes)
            (run_dir / "input.dat").write_bytes(input_bytes)
            state = initial_state(run_id, cobol_name, input_name)
            self._cache[run_id] = state
            self._write(state)
            self.append_event(run_id, "run.created", {"cobol": cobol_name, "input": input_name})
            return state

    def directory(self, run_id: str) -> Path:
        return RUNS_DIR / run_id

    def get(self, run_id: str) -> dict | None:
        with self._lock:
            self._ensure_loaded()
            if run_id in self._cache:
                return json.loads(json.dumps(self._cache[run_id]))
            path = self.directory(run_id) / "run.json"
            if path.exists():
                state = json.loads(path.read_text(encoding="utf-8"))
                self._cache[run_id] = state
                return json.loads(json.dumps(state))
        return None

    def save(self, state: dict) -> None:
        with self._lock:
            state["updated_at"] = now_iso()
            self._cache[state["id"]] = state
            self._write(state)

    def patch(self, run_id: str, **changes) -> dict:
        with self._lock:
            state = self.get(run_id)
            if state is None:
                raise KeyError(run_id)
            state.update(changes)
            self.save(state)
            return state

    def _write(self, state: dict) -> None:
        directory = self.directory(state["id"])
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "run.json"
        temporary = directory / "run.json.tmp"
        temporary.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    def list(self, limit: int = 20) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            items = []
            for state in self._cache.values():
                items.append(
                    {
                        "id": state["id"],
                        "status": state["status"],
                        "phase": state["phase"],
                        "created_at": state["created_at"],
                        "cobol_name": state["source"]["cobol_name"],
                        "input_name": state["source"]["input_name"],
                        "records": state["overall"].get("records_compared", 0),
                        "verified": state["overall"].get("verified", 0),
                        "failed": state["overall"].get("failed", 0),
                        "untested": state["overall"].get("untested", 0),
                    }
                )
            items.sort(key=lambda item: item["created_at"], reverse=True)
            return items[:limit]

    def append_event(self, run_id: str, event: str, data: dict | None = None) -> None:
        directory = self.directory(run_id)
        directory.mkdir(parents=True, exist_ok=True)
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event,
            "data": data or {},
        }
        with self._lock:
            with (directory / "log.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def read_events(self, run_id: str) -> list[dict]:
        path = self.directory(run_id) / "log.jsonl"
        if not path.exists():
            return []
        events = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return events

    def write_artifact(self, run_id: str, name: str, content: str | bytes) -> Path:
        path = self.directory(run_id) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path


store = RunStore()
