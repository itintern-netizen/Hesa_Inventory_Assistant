"""Settings, read from the environment or .env. Model names come from .env (defaults below are the\ncurrent Gemini ids); the key is never in code."""
import sys
from dataclasses import dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "db"))
from common import setting  # noqa: E402


# No cloud tracing: LangChain/LangGraph would send runs to LangSmith only if these were set.
import os  # noqa: E402
# Local only by default. Docker Compose sets APP_HOST=0.0.0.0 inside the container and publishes
# the port on the host's 127.0.0.1 only.
HOST = os.environ.get("APP_HOST", "127.0.0.1")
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
    # Speed and outdoor noise (all optional in .env; safe defaults). Live API automatic activity detection:
    vad_start: str = "low"           # VOICE_VAD_START_SENSITIVITY low|high: low = background noise rarely starts a turn
    vad_end: str = "low"             # VOICE_VAD_END_SENSITIVITY low|high: high ends turns sooner (may cut pauses)
    vad_prefix_ms: int = 300         # VOICE_VAD_PREFIX_MS: speech needed before a turn starts (short noises ignored)
    vad_silence_ms: int = 600        # VOICE_VAD_SILENCE_MS: end-of-speech wait
    thinking_level: str | None = "minimal"   # LIVE_THINKING_LEVEL minimal|low|medium|high, or "default" to send none
    capture_ms: int = 20             # VOICE_CAPTURE_MS: mic chunk length sent to the server (20-40)
    tool_wait_ms: int = 1000         # VOICE_TOOL_WAIT_MS: show "Checking…" when a tool takes longer
    resume_seconds: int = 300        # VOICE_RESUME_SECONDS: a dropped call may resume its live session this long
    # Noisy place mode (pre-call choice, or switched on by the measured background noise). Low start sensitivity,
    # a longer speech prefix and a longer end-of-speech wait. Prefix padding is never below 300 ms.
    noisy_vad_prefix_ms: int = 500   # VOICE_NOISY_PREFIX_MS
    noisy_vad_silence_ms: int = 900  # VOICE_NOISY_SILENCE_MS
    noisy_auto_db: int = -42         # VOICE_NOISY_AUTO_DB: measured background level (dBFS) at or above this = noisy place
    # Browser audio processing (web/public/voice/audio-dsp.js); sent to the browser by /api/voice/status.
    hpf_hz: int = 100                # VOICE_HPF_HZ: gentle high-pass filter
    alc_target_db: int = -20         # VOICE_ALC_TARGET_DB: level soft speech is lifted towards (RMS dBFS)
    alc_max_gain_db: int = 12        # VOICE_ALC_MAX_GAIN_DB: cap on the boost for soft speakers
    noise_cal_ms: int = 1200         # VOICE_NOISE_CAL_MS: background noise is measured this long before the call connects (0 = off)
    barge_db: int = -32              # VOICE_BARGE_DB: level needed to interrupt while the assistant is talking
    barge_ms: int = 200              # VOICE_BARGE_MS: how long it must last
    vocab_words: int = 150           # VOICE_VOCAB_WORDS: brand/product words added to the call instruction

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
        vad_start=_choice("VOICE_VAD_START_SENSITIVITY", ("low", "high"), "low"),
        vad_end=_choice("VOICE_VAD_END_SENSITIVITY", ("low", "high"), "low"),
        vad_prefix_ms=_int("VOICE_VAD_PREFIX_MS", 300, 300, 2000),
        vad_silence_ms=_int("VOICE_VAD_SILENCE_MS", 600, 200, 3000),
        thinking_level=(None if (t := _choice("LIVE_THINKING_LEVEL", ("minimal", "low", "medium", "high", "default"),
                                              "minimal")) == "default" else t),
        capture_ms=_int("VOICE_CAPTURE_MS", 20, 20, 40),
        tool_wait_ms=_int("VOICE_TOOL_WAIT_MS", 1000, 300, 10000),
        resume_seconds=_int("VOICE_RESUME_SECONDS", 300, 0, 3600),
        noisy_vad_prefix_ms=_int("VOICE_NOISY_PREFIX_MS", 500, 300, 2000),
        noisy_vad_silence_ms=_int("VOICE_NOISY_SILENCE_MS", 900, 200, 3000),
        noisy_auto_db=_int("VOICE_NOISY_AUTO_DB", -42, -80, -10),
        hpf_hz=_int("VOICE_HPF_HZ", 100, 20, 300),
        alc_target_db=_int("VOICE_ALC_TARGET_DB", -20, -40, -6),
        alc_max_gain_db=_int("VOICE_ALC_MAX_GAIN_DB", 12, 0, 24),
        noise_cal_ms=_int("VOICE_NOISE_CAL_MS", 1200, 0, 3000),
        barge_db=_int("VOICE_BARGE_DB", -32, -60, -10),
        barge_ms=_int("VOICE_BARGE_MS", 200, 40, 1000),
        vocab_words=_int("VOICE_VOCAB_WORDS", 150, 0, 400),
    )


def _int(name, default, low, high):
    try:
        v = int(str(setting(name) or default).strip())
    except ValueError:
        return default
    return min(high, max(low, v))


def _choice(name, allowed, default):
    v = (setting(name) or "").strip().lower()
    return v if v in allowed else default


def load():
    """Never stops the app: without GEMINI_API_KEY the app starts and model calls report it."""
    g = gemini()
    temp = _s("LLM_TEMPERATURE")
    return Settings(llm_model=g.logic_model, llm_api_key=g.api_key, llm_timeout=g.timeout,
                    llm_temperature=float(temp) if temp else None, port=int(_s("APP_PORT", 8000)))
