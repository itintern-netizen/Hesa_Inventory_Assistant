"""Settings, read from the environment or .env. Model names come from .env (defaults below are the\ncurrent Gemini ids); the key is never in code."""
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


def _s(key, default=None):
    v = (setting(key) or "").strip()
    return v or default


@dataclass(frozen=True)
class GeminiSettings:
    """All models are Gemini, through the google-genai SDK with a Google AI Studio key (app/gemini.py)."""
    api_key: str | None
    live_model: str          # real-time voice
    logic_model: str         # order and stock logic, function calling, the chat agents
    embed_model: str         # noisy product names -> GJ/MP catalog (app/product_vectors.py)
    timeout: float


def gemini():
    return GeminiSettings(api_key=_s("GEMINI_API_KEY"), live_model=_s("LIVE_MODEL", "gemini-3.8-live"),
                          logic_model=_s("LOGIC_MODEL", "gemini-3.5-flash-lite"),
                          embed_model=_s("EMBED_MODEL", "gemini-embedding-2"),
                          timeout=float(_s("LLM_TIMEOUT", 60)))


@dataclass(frozen=True)
class Settings:
    llm_model: str                  # LOGIC_MODEL (see app/models.py)
    llm_api_key: str | None
    llm_timeout: float
    llm_temperature: float | None   # None: the model's default (recommended for Gemini 3.x)
    port: int
    llm_provider: str = "gemini"

    def with_model(self, model):
        """A copy pointing at another Gemini model (used by the model comparison)."""
        return replace(self, llm_model=model)


@dataclass(frozen=True)
class VoiceSettings:
    """Real-time voice call (app/voice_call.py). The app starts without a key; calls are then off."""
    api_key: str | None
    model: str | None
    language_code: str | None      # optional, e.g. hi-IN; unset lets the model follow the officer
    voice_name: str | None         # optional prebuilt voice
    allowed_origins: tuple
    max_call_seconds: int

    @property
    def available(self):
        return bool(self.api_key and self.model)


def voice():
    origins = setting("VOICE_ALLOWED_ORIGINS") or "http://localhost:3000,http://127.0.0.1:3000"
    return VoiceSettings(
        api_key=gemini().api_key,
        model=gemini().live_model,
        language_code=(setting("LIVE_LANGUAGE_CODE") or "").strip() or None,
        voice_name=(setting("LIVE_VOICE") or "").strip() or None,
        allowed_origins=tuple(o.strip().rstrip("/") for o in origins.split(",") if o.strip()),
        max_call_seconds=int(setting("VOICE_MAX_CALL_SECONDS") or 900),
    )


def load():
    """Never stops the app: without GEMINI_API_KEY the app starts and model calls report it."""
    g = gemini()
    temp = _s("LLM_TEMPERATURE")
    return Settings(llm_model=g.logic_model, llm_api_key=g.api_key, llm_timeout=g.timeout,
                    llm_temperature=float(temp) if temp else None, port=int(_s("APP_PORT", 8000)))
