"""The one place that creates chat models. Everything else asks for a LangChain chat model here
and never imports a provider library or names a model.

All models are Gemini (LOGIC_MODEL in .env, default gemini-3.5-flash-lite), called with the
official google-genai SDK and a Google AI Studio key (GEMINI_API_KEY). No Vertex, no Ollama.
GeminiChatModel is a LangChain BaseChatModel, so the agents keep calling model.invoke(messages).

Without a key the app still starts: invoke() raises GeminiKeyMissing, and the agents already fall
back without guessing (the Supervisor routes to the Product Resolver, which uses the product search).
"""
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult

import config
import gemini


class GeminiChatModel(BaseChatModel):
    model: str
    temperature: float | None = None
    json_output: bool = False

    @property
    def _llm_type(self) -> str:
        return "google-genai"

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None,
                  **kwargs: Any) -> ChatResult:
        from google.genai import types
        system = "\n\n".join(str(m.content) for m in messages if isinstance(m, SystemMessage)) or None
        contents = [types.Content(role="model" if isinstance(m, AIMessage) else "user",
                                  parts=[types.Part(text=str(m.content))])
                    for m in messages if not isinstance(m, SystemMessage)]
        if not contents:
            contents = [types.Content(role="user", parts=[types.Part(text="Answer now.")])]
        cfg = types.GenerateContentConfig(
            system_instruction=system, temperature=self.temperature, stop_sequences=stop,
            response_mime_type="application/json" if self.json_output else None)
        resp = gemini.client().models.generate_content(model=self.model, contents=contents, config=cfg)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=resp.text or ""))])


def make_chat_model(settings=None, *, json_output=False) -> BaseChatModel:
    """A Gemini chat model. json_output asks for a JSON reply; callers still validate it."""
    s = settings or config.load()
    return GeminiChatModel(model=s.llm_model, temperature=s.llm_temperature, json_output=json_output)
