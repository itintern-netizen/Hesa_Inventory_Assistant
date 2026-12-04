"""Settings, read from the environment or .env. No model names or URLs in code."""
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "db"))
from common import setting  # noqa: E402

HOST = "127.0.0.1"   # local only, by design


@dataclass(frozen=True)
class Settings:
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    llm_timeout: float
    port: int


def load():
    missing = [k for k in ("LLM_BASE_URL", "LLM_MODEL") if not setting(k)]
    if missing:
        raise SystemExit(f"Set {', '.join(missing)} in .env (see .env.example).")
    return Settings(
        llm_base_url=setting("LLM_BASE_URL").rstrip("/"),
        llm_model=setting("LLM_MODEL"),
        llm_api_key=setting("LLM_API_KEY") or "none",
        llm_timeout=float(setting("LLM_TIMEOUT") or 60),
        port=int(setting("APP_PORT") or 8000),
    )
