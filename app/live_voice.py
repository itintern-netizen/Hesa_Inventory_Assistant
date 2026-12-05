"""Real-time voice provider adapter. The one place that talks to a live speech model.

Today: Gemini Live through the official google-genai SDK, with a Google AI Studio key
(GEMINI_API_KEY, backend only) and LIVE_MODEL from .env. No Vertex.
To change provider, write another class with the same methods (send_audio, audio_paused,
send_text, send_tool_results, events, close) and return it from open_live(). The call handler
(app/voice_call.py) and the tools (app/voice_tools.py) do not change.

Events yielded by events() (plain dicts, provider-neutral):
  {"type": "audio", "data": bytes}                  24 kHz 16-bit mono PCM to play now
  {"type": "input_text", "text": str}               what the officer said (transcription, partial)
  {"type": "output_text", "text": str}              what the agent is saying (transcription, partial)
  {"type": "interrupted"}                           the officer spoke over the agent: clear playback
  {"type": "turn_complete"}
  {"type": "tool_calls", "calls": [{"id", "name", "args"}]}
  {"type": "tool_cancel", "ids": [...]}
  {"type": "reconnecting"} / {"type": "reconnected"}

API details follow the current Live API docs (aistudio.google.com/docs/live-api) and the installed
SDK: session.receive() ends after each model turn, so it is called in a loop; GoAway is followed by
a reconnect with the last session-resumption handle; sliding-window context compression lifts the
15-minute audio session cap.
"""
import logging

log = logging.getLogger("voice")

INPUT_RATE = 16000
OUTPUT_RATE = 24000


class LiveUnavailable(Exception):
    """No key, no model, or the provider SDK is missing."""


def open_live(settings, system_instruction, tools):
    """A not-yet-connected live session for the configured provider. tools: [{"name",
    "description", "parameters": JSON schema}]."""
    if not settings.available:
        raise LiveUnavailable("no key or model set")
    return GeminiLive(settings, system_instruction, tools)


class GeminiLive:
    def __init__(self, settings, system_instruction, tools):
        try:
            from google import genai
            from google.genai import types
        except ImportError as e:            # requirements.txt lists google-genai
            raise LiveUnavailable("google-genai is not installed") from e
        self._genai, self.types = genai, types
        self._settings = settings
        self._system = system_instruction
        self._tools = tools
        self._client = None
        self._cm = None
        self._session = None
        self._handle = None                 # session resumption handle
        self._closed = False

    # ---------------------------------------------------------------- connection

    def _config(self):
        t = self.types
        speech = {}
        if self._settings.voice_name:
            speech["voice_config"] = t.VoiceConfig(
                prebuilt_voice_config=t.PrebuiltVoiceConfig(voice_name=self._settings.voice_name))
        if self._settings.language_code:
            speech["language_code"] = self._settings.language_code
        decls = [t.FunctionDeclaration(name=x["name"], description=x["description"],
                                       parameters_json_schema=x["parameters"],
                                       behavior=t.Behavior.BLOCKING)     # speak only after the result
                 for x in self._tools]
        return t.LiveConnectConfig(
            response_modalities=[t.Modality.AUDIO],
            system_instruction=self._system,
            tools=[t.Tool(function_declarations=decls)],
            input_audio_transcription=t.AudioTranscriptionConfig(),
            output_audio_transcription=t.AudioTranscriptionConfig(),
            speech_config=t.SpeechConfig(**speech) if speech else None,
            # Outdoor noise: start of speech needs a clearer voice; wait a little longer before
            # deciding the officer has finished (docs recommend 500-800 ms).
            realtime_input_config=t.RealtimeInputConfig(
                automatic_activity_detection=t.AutomaticActivityDetection(
                    disabled=False,
                    start_of_speech_sensitivity=t.StartSensitivity.START_SENSITIVITY_LOW,
                    end_of_speech_sensitivity=t.EndSensitivity.END_SENSITIVITY_LOW,
                    prefix_padding_ms=200,
                    silence_duration_ms=700)),
            context_window_compression=t.ContextWindowCompressionConfig(sliding_window=t.SlidingWindow()),
            session_resumption=t.SessionResumptionConfig(handle=self._handle),
        )

    async def connect(self):
        if self._client is None:
            self._client = self._genai.Client(api_key=self._settings.api_key,
                                              http_options={"api_version": "v1beta"})
        self._cm = self._client.aio.live.connect(model=self._settings.model, config=self._config())
        self._session = await self._cm.__aenter__()

    async def _disconnect(self):
        cm, self._cm, self._session = self._cm, None, None
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:
                pass

    async def close(self):
        self._closed = True
        await self._disconnect()

    # ---------------------------------------------------------------- sending

    async def send_audio(self, pcm16k: bytes):
        if self._session is not None:
            await self._session.send_realtime_input(
                audio=self.types.Blob(data=pcm16k, mime_type=f"audio/pcm;rate={INPUT_RATE}"))

    async def audio_paused(self):
        """Mic muted: tell the model the stream has paused so it does not wait for more."""
        if self._session is not None:
            await self._session.send_realtime_input(audio_stream_end=True)

    async def send_text(self, text: str):
        """A note from the app (for example, the officer tapped a card). In order with the turns."""
        if self._session is not None:
            await self._session.send_client_content(
                turns=self.types.Content(role="user", parts=[self.types.Part(text=text)]), turn_complete=True)

    async def send_tool_results(self, results):
        """results: [{"id", "name", "response": dict}]"""
        if self._session is not None:
            await self._session.send_tool_response(function_responses=[
                self.types.FunctionResponse(id=r["id"], name=r["name"], response=r["response"]) for r in results])

    # ---------------------------------------------------------------- receiving

    async def events(self):
        while not self._closed:
            reconnect = False
            try:
                async for msg in self._session.receive():
                    for ev in self._translate(msg):
                        yield ev
                    if msg.go_away is not None:
                        reconnect = True
                        break
            except Exception:
                if self._closed:
                    return
                if not self._handle:
                    raise
                log.info("live connection lost; resuming")
                reconnect = True
            if reconnect and not self._closed:
                if not self._handle:
                    raise ConnectionError("the live session ended and cannot be resumed")
                yield {"type": "reconnecting"}
                await self._disconnect()
                await self.connect()
                yield {"type": "reconnected"}

    def _translate(self, msg):
        upd = msg.session_resumption_update
        if upd is not None and upd.resumable and upd.new_handle:
            self._handle = upd.new_handle
        sc = msg.server_content
        if sc is not None:
            if sc.interrupted:
                yield {"type": "interrupted"}
            if sc.input_transcription is not None and sc.input_transcription.text:
                yield {"type": "input_text", "text": sc.input_transcription.text}
            if sc.model_turn is not None:
                for part in sc.model_turn.parts or []:
                    if part.inline_data is not None and part.inline_data.data:
                        yield {"type": "audio", "data": part.inline_data.data}
            if sc.output_transcription is not None and sc.output_transcription.text:
                yield {"type": "output_text", "text": sc.output_transcription.text}
            if sc.turn_complete:
                yield {"type": "turn_complete"}
        if msg.tool_call is not None and msg.tool_call.function_calls:
            yield {"type": "tool_calls", "calls": [{"id": c.id, "name": c.name, "args": dict(c.args or {})}
                                                   for c in msg.tool_call.function_calls]}
        if msg.tool_call_cancellation is not None and msg.tool_call_cancellation.ids:
            yield {"type": "tool_cancel", "ids": list(msg.tool_call_cancellation.ids)}
