"""Settings, read from the environment or .env. No provider, model name or URL in code."""
import sys
from dataclasses import dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "db"))
from common import setting  # noqa: E402

HOST = "127.0.0.1"   # local only, by design

# No cloud tracing: LangChain/LangGraph would send runs to LangSmith only if these were set.
import os  # noqa: E402
for _k in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_k] = "false"


@dataclass(frozen=True)
class Settings:
    llm_provider: str        # openai_compatible | ollama | google_genai  (see app/models.py)
    llm_model: str
    llm_base_url: str | None
    llm_api_key: str | None
    llm_timeout: float
    llm_temperature: float
    port: int

    def with_model(self, model):
        """A copy pointing at another model of the same provider (used by the model comparison)."""
        return replace(self, llm_model=model)


def load():
    provider = (setting("LLM_PROVIDER") or "openai_compatible").strip().lower()
    if not setting("LLM_MODEL"):
        raise SystemExit("Set LLM_MODEL in .env (see .env.example).")
    if provider in ("openai_compatible", "ollama") and not setting("LLM_BASE_URL"):
        raise SystemExit(f"Set LLM_BASE_URL in .env for provider {provider}.")
    base = setting("LLM_BASE_URL")
    return Settings(
        llm_provider=provider,
        llm_model=setting("LLM_MODEL"),
        llm_base_url=base.rstrip("/") if base else None,
        llm_api_key=setting("LLM_API_KEY") or None,
        llm_timeout=float(setting("LLM_TIMEOUT") or 60),
        llm_temperature=float(setting("LLM_TEMPERATURE") or 0),
        port=int(setting("APP_PORT") or 8000),
    )
