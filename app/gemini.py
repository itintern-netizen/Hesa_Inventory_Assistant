"""The one Gemini client for the app: official google-genai SDK, Google AI Studio key only
(GEMINI_API_KEY in .env, read on the backend only). No Vertex.

The app starts without a key. Anything that needs the model raises GeminiKeyMissing, and the
screens say KEY_MISSING_TEXT.
"""
import threading

import config

KEY_MISSING_TEXT = "Gemini key not set"


class GeminiKeyMissing(RuntimeError):
    def __init__(self):
        super().__init__(KEY_MISSING_TEXT + " (add GEMINI_API_KEY to .env and restart)")


_lock = threading.Lock()
_client = None
_client_key = None


def key_set():
    return bool(config.gemini().api_key)


def client():
    """A shared genai.Client for generate_content and embed_content (v1beta, per the current docs)."""
    global _client, _client_key
    g = config.gemini()
    if not g.api_key:
        raise GeminiKeyMissing()
    with _lock:
        if _client is None or _client_key != g.api_key:
            from google import genai
            from google.genai import types
            _client = genai.Client(api_key=g.api_key, http_options=types.HttpOptions(
                api_version="v1beta", timeout=int(g.timeout * 1000)))
            _client_key = g.api_key
        return _client


def status():
    g = config.gemini()
    return {"gemini_key_set": bool(g.api_key), "message": None if g.api_key else KEY_MISSING_TEXT,
            "live_model": g.live_model, "logic_model": g.logic_model, "embed_model": g.embed_model}
