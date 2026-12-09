from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .cobol_runtime import cobol_runtime
from .config import SAMPLE_DIR, STATIC_DIR, settings
from .gemini import gemini
from .models import CreateRunResponse, ReviewRequest
from .pipeline import apply_review, run_pipeline
from .store import store


app = FastAPI(title="TRACE · Verified AI Modernization", version="1.0.0")
app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict:
    runtime = cobol_runtime.status()
    return {
        "ok": True,
        "gemini": gemini.status(),
        "cobol": runtime,
        "sample": {
            "cobol_name": "interest_tax.cob",
            "input_name": "sample_input.dat",
            "cobol_lines": len((SAMPLE_DIR / "interest_tax.cob").read_text(encoding="utf-8").splitlines()),
            "input_records": len((SAMPLE_DIR / "sample_input.dat").read_text(encoding="utf-8").splitlines()),
            "hash": gemini.sample_hash()[:16],
        },
        "privacy": "Only public/synthetic COBOL and synthetic records are sent to Gemini. Free-tier data may be used by Google.",
    }


@app.get("/api/sample")
def sample_files() -> dict:
    return {
        "cobol_name": "interest_tax.cob",
        "input_name": "sample_input.dat",
        "cobol": (SAMPLE_DIR / "interest_tax.cob").read_text(encoding="utf-8"),
        "input": (SAMPLE_DIR / "sample_input.dat").read_text(encoding="utf-8"),
        "description": "Synthetic MIT-licensed interest/tax batch module with an inactive late-penalty paragraph.",
    }


@app.get("/api/runs")
def list_runs(limit: int = 20) -> dict:
    return {"runs": store.list(limit=max(1, min(limit, 100)))}


@app.post("/api/runs", response_model=CreateRunResponse)
async def create_run(
    cobol: UploadFile | None = File(default=None),
    sample_input: UploadFile | None = File(default=None),
    inject_mismatch: bool = Form(default=True),
) -> CreateRunResponse:
    cobol_bytes = await cobol.read() if cobol is not None else (SAMPLE_DIR / "interest_tax.cob").read_bytes()
    input_bytes = (
        await sample_input.read() if sample_input is not None else (SAMPLE_DIR / "sample_input.dat").read_bytes()
    )
    cobol_name = cobol.filename if cobol is not None and cobol.filename else "interest_tax.cob"
    input_name = sample_input.filename if sample_input is not None and sample_input.filename else "sample_input.dat"
    if not cobol_bytes.strip() or not input_bytes.strip():
        raise HTTPException(status_code=400, detail="COBOL module and sample input must both be non-empty.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_id = f"run_{stamp}_{uuid.uuid4().hex[:5]}"
    state = store.create(run_id, cobol_bytes, input_bytes, cobol_name, input_name)
    state["config"]["inject_mismatch"] = inject_mismatch
    store.save(state)
    store.append_event(run_id, "run.queued", {"inject_mismatch": inject_mismatch, "gemini": gemini.status()["mode"]})
    thread = threading.Thread(target=run_pipeline, args=(run_id,), name=f"pipeline-{run_id}", daemon=True)
    thread.start()
    return CreateRunResponse(id=run_id, status="queued")


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict:
    state = store.get(run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return state


@app.get("/api/runs/{run_id}/log")
def get_run_log(run_id: str) -> dict:
    state = store.get(run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Run not found")
    eval_path = store.directory(run_id) / "eval.json"
    evaluation = None
    if eval_path.exists():
        try:
            evaluation = json.loads(eval_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            evaluation = None
    return {
        "id": run_id,
        "events": store.read_events(run_id),
        "evaluation": evaluation,
        "gemini": state.get("gemini", {}),
        "runtime": state.get("runtime", {}),
        "privacy": state.get("privacy"),
    }


@app.post("/api/runs/{run_id}/review")
def review_run(run_id: str, request: ReviewRequest) -> dict:
    try:
        state = apply_review(
            run_id,
            request.action,
            request.function_name,
            request.edited_code,
            request.reviewer,
            request.notes,
        )
        return state
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/runs/{run_id}/artifacts")
def list_artifacts(run_id: str) -> dict:
    if store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Run not found")
    root = store.directory(run_id)
    files = []
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_file() and path.name not in {"run.json"}:
            files.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "size": path.stat().st_size,
                }
            )
    return {"id": run_id, "files": files}


@app.get("/api/runs/{run_id}/artifacts/{artifact_path:path}")
def get_artifact(run_id: str, artifact_path: str):
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", artifact_path) or ".." in artifact_path:
        raise HTTPException(status_code=400, detail="Invalid artifact path")
    path = (store.directory(run_id) / artifact_path).resolve()
    root = store.directory(run_id).resolve()
    if root not in path.parents and path != root:
        raise HTTPException(status_code=400, detail="Invalid artifact path")
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    if path.suffix in {".py", ".json", ".txt", ".cob", ".dat", ".jsonl"}:
        return FileResponse(path, media_type="text/plain; charset=utf-8", filename=path.name)
    return FileResponse(path)


@app.on_event("startup")
def mark_stale_runs() -> None:
    for item in store.list(limit=100):
        if item["status"] in {"queued", "running"}:
            state = store.get(item["id"])
            if state:
                # A server restart cannot resume an in-memory pipeline thread.
                state["status"] = "error"
                state["phase"] = "error"
                state["error"] = {
                    "message": "Server restarted while this run was in flight. Please re-run the verification.",
                    "kind": "stale-run",
                }
                for step in state["steps"]:
                    if step["status"] == "running":
                        step["status"] = "error"
                store.save(state)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=False)
