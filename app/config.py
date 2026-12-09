from __future__ import annotations

import os
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
STATIC_DIR = APP_DIR / "static"
FIXTURE_DIR = APP_DIR / "fixtures"
SAMPLE_DIR = ROOT / "sample"
RUNS_DIR = ROOT / "runs"
CACHE_DIR = ROOT / "cache"
EVAL_DIR = ROOT / "eval"
TOOLS_DIR = ROOT / "tools"
GNUCOBOL_WIN = TOOLS_DIR / "gnucobol-portable"


def _load_dotenv() -> None:
    """Tiny .env loader so the prototype has no extra runtime dependency."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


def env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class Settings:
    gemini_model: str = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    gemini_api_key: str = os.environ.get("GEMINI_API_KEY", "").strip()
    gemini_max_retries: int = int(os.environ.get("GEMINI_MAX_RETRIES", "4"))
    gemini_backoff_base: float = float(os.environ.get("GEMINI_BACKOFF_BASE", "1.0"))
    force_cache_refresh: bool = env_bool("GEMINI_FORCE_REFRESH", False)
    allow_demo_fallback: bool = env_bool("ALLOW_DEMO_FALLBACK", True)
    cobol_runtime: str = os.environ.get("COBOL_RUNTIME", "auto").strip().lower()
    cobol_docker_image: str = os.environ.get("COBOL_DOCKER_IMAGE", "trace-cobol-runner:1.0")
    step_delay_ms: int = int(os.environ.get("DEMO_STEP_DELAY_MS", "120"))
    max_repairs: int = int(os.environ.get("MAX_REPAIR_ATTEMPTS", "3"))
    python_timeout: int = int(os.environ.get("PYTHON_RUN_TIMEOUT", "15"))

    @property
    def gemini_live(self) -> bool:
        return bool(self.gemini_api_key)


settings = Settings()

for folder in (RUNS_DIR, CACHE_DIR, EVAL_DIR):
    folder.mkdir(parents=True, exist_ok=True)
