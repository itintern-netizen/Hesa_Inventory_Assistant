"""The one place that creates chat models. Everything else asks for a LangChain chat model here
and never imports a provider library or names a model.

Provider, model, base URL and key come from config (.env):

  LLM_PROVIDER=openai_compatible   any OpenAI-compatible server, e.g. Ollama at <host>:11434/v1
                                   package: langchain-openai (installed)
  LLM_PROVIDER=ollama              Ollama's native API, LLM_BASE_URL=http://<host>:11434
                                   package: langchain-ollama (not installed)
  LLM_PROVIDER=google_genai        Gemini, LLM_API_KEY=<key>, LLM_BASE_URL unused
                                   package: langchain-google-genai (not installed)

Switching to Gemini later: install langchain-google-genai, then set LLM_PROVIDER, LLM_MODEL
and LLM_API_KEY. No code changes.
"""
from langchain_core.language_models.chat_models import BaseChatModel

import config

PROVIDERS = ("openai_compatible", "ollama", "google_genai")


def make_chat_model(settings=None, *, json_output=False) -> BaseChatModel:
    """A chat model for the configured provider. json_output asks the provider for a JSON object
    reply in its own way; callers still validate whatever comes back."""
    s = settings or config.load()
    if s.llm_provider == "openai_compatible":
        from langchain_openai import ChatOpenAI
        model = ChatOpenAI(model=s.llm_model, base_url=s.llm_base_url, api_key=s.llm_api_key or "none",
                           temperature=s.llm_temperature, timeout=s.llm_timeout, max_retries=1)
        return model.bind(response_format={"type": "json_object"}) if json_output else model
    if s.llm_provider == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=s.llm_model, base_url=s.llm_base_url, temperature=s.llm_temperature,
                          format="json" if json_output else None)
    if s.llm_provider == "google_genai":
        from langchain_google_genai import ChatGoogleGenerativeAI
        extra = {"response_mime_type": "application/json"} if json_output else {}
        return ChatGoogleGenerativeAI(model=s.llm_model, google_api_key=s.llm_api_key,
                                      temperature=s.llm_temperature, timeout=s.llm_timeout, **extra)
    raise SystemExit(f"Unknown LLM_PROVIDER {s.llm_provider!r}; use one of {', '.join(PROVIDERS)}.")
