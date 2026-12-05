// Real-time voice call engine: mic -> 16 kHz PCM -> WebSocket (/api/voice/ws, forwarded to FastAPI
// by next.config.ts) -> live model; 24 kHz PCM replies are played as soon as they arrive.
// The model and the key live only on the server (app/live_voice.py). Nothing here books anything:
// cards that arrive during the call are shown on screen and need a tap, as when typing.
import type { ChatReply } from "../types";

export type CallStatus = "idle" | "connecting" | "listening" | "speaking" | "ending" | "ended" | "error";

export type CallErrorCode =
  | "mic_denied"
  | "no_mic"
  | "unsupported"
  | "connection_lost"
  | "session_timeout"
  | "signed_out"
  | "no_key"
  | "provider_unavailable"
  | "call_limit";

export const CALL_ERROR_TEXT: Record<CallErrorCode, string> = {
  mic_denied: "Microphone permission was denied. Allow the microphone for this site in the browser settings, or type your message.",
  no_mic: "No microphone was found. Connect one, or type your message.",
  unsupported: "Voice calls are not supported in this browser. Use Chrome or Edge, or type your message.",
  connection_lost: "The call connection dropped. Nothing was booked by voice. Start the call again, or type your message.",
  session_timeout: "Your session has timed out. Please sign in again.",
  signed_out: "Please sign in again, then start the call.",
  no_key: "Voice calls are not set up on this server yet. Please type your message.",
  provider_unavailable: "The voice service could not be reached. Please type your message, or try the call again.",
  call_limit: "The call reached its time limit. Start a new call if you need more.",
};

/** Call language: "auto" lets the assistant follow the officer; any other is used for the whole call. */
export type CallLanguage = "auto" | "en" | "hi" | "te" | "gu";
export const CALL_LANGUAGES: { code: CallLanguage; label: string }[] = [
  { code: "auto", label: "Auto" },
  { code: "en", label: "English" },
  { code: "hi", label: "हिन्दी (Hindi)" },
  { code: "te", label: "తెలుగు (Telugu)" },
  { code: "gu", label: "ગુજરાતી (Gujarati)" },
];

export type TranscriptLine = { id: number; role: "officer" | "agent"; text: string };

export type CallEvents = {
  onStatus: (s: CallStatus) => void;
  onTranscript: (lines: TranscriptLine[]) => void;
  onReply: (asked: string, reply: ChatReply) => void;
  onError: (code: CallErrorCode, message: string) => void;
  onNote: (text: string) => void;
};

const IN_RATE = 16000;
const OUT_RATE = 24000;

export class LiveCall {
  private ws: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private micCtx: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;
  private outCtx: AudioContext | null = null;
  private playing = new Set<AudioBufferSourceNode>();
  private nextStart = 0;
  private lines: TranscriptLine[] = [];
  private lineId = 0;
  private breakNext = false;
  private status: CallStatus = "idle";
  private muted = false;
  private failed = false;
  private finished = false;

  constructor(
    private language: CallLanguage,
    private ev: CallEvents,
  ) {}

  private set(s: CallStatus) {
    if (this.status === s) return;
    this.status = s;
    this.ev.onStatus(s);
  }

  async start() {
    this.set("connecting");
    if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === "undefined" || typeof WebSocket === "undefined")
      return this.fail("unsupported");
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { noiseSuppression: true, echoCancellation: true, autoGainControl: true, channelCount: 1 },
      });
    } catch (e) {
      const name = (e as DOMException)?.name;
      return this.fail(name === "NotFoundError" || name === "OverconstrainedError" ? "no_mic" : "mic_denied");
    }
    if (this.finished) return this.cleanup();
    try {
      this.outCtx = new AudioContext({ sampleRate: OUT_RATE });
      this.micCtx = new AudioContext();
      await this.micCtx.audioWorklet.addModule("/voice/pcm-capture.js");
    } catch {
      return this.fail("unsupported");
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/api/voice/ws?lang=${encodeURIComponent(this.language)}`);
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onmessage = (m) => this.onMessage(m);
    ws.onclose = () => {
      if (!this.finished && !this.failed) this.fail("connection_lost");
      else this.cleanup();
    };
    ws.onerror = () => {
      /* onclose follows */
    };
  }

  /** Begin sending mic audio (after the server says it is ready). */
  private startMic() {
    if (!this.micCtx || !this.stream) return;
    const src = this.micCtx.createMediaStreamSource(this.stream);
    const node = new AudioWorkletNode(this.micCtx, "pcm-capture");
    node.port.onmessage = (e: MessageEvent<ArrayBuffer>) => {
      if (!this.muted && this.ws?.readyState === WebSocket.OPEN) this.ws.send(e.data);
    };
    src.connect(node);
    this.node = node;
    void this.micCtx.resume();
    void this.outCtx?.resume();
  }

  private onMessage(m: MessageEvent) {
    if (m.data instanceof ArrayBuffer) return this.play(m.data);
    let data: { type: string; [k: string]: unknown };
    try {
      data = JSON.parse(String(m.data));
    } catch {
      return;
    }
    switch (data.type) {
      case "ready":
        this.set("listening");
        this.startMic();
        break;
      case "transcript":
        this.addText(data.role as "officer" | "agent", String(data.text ?? ""));
        break;
      case "interrupted":
        this.clearPlayback(); // barge-in: the officer spoke over the agent
        break;
      case "turn_complete":
        this.lineBreak();
        break;
      case "reply":
        this.ev.onReply(String(data.asked ?? ""), data.reply as ChatReply);
        break;
      case "status":
        this.ev.onNote(String(data.text ?? ""));
        break;
      case "error":
        this.fail(data.code as CallErrorCode, String(data.message ?? ""));
        break;
      case "ended":
        this.finished = true;
        break;
    }
  }

  private play(buf: ArrayBuffer) {
    const ctx = this.outCtx;
    if (!ctx || this.finished) return;
    const pcm = new Int16Array(buf);
    const audio = ctx.createBuffer(1, pcm.length, OUT_RATE);
    const ch = audio.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 0x8000;
    const src = ctx.createBufferSource();
    src.buffer = audio;
    src.connect(ctx.destination);
    const at = Math.max(ctx.currentTime + 0.02, this.nextStart);
    src.start(at);
    this.nextStart = at + audio.duration;
    this.playing.add(src);
    this.set("speaking");
    src.onended = () => {
      this.playing.delete(src);
      if (this.playing.size === 0 && this.status === "speaking") this.set("listening");
    };
  }

  /** Stop and drop everything queued for playback, at once. */
  clearPlayback() {
    for (const s of this.playing) {
      s.onended = null;
      try {
        s.stop();
      } catch {
        /* already stopped */
      }
    }
    this.playing.clear();
    this.nextStart = 0;
    if (this.status === "speaking") this.set("listening");
  }

  private addText(role: "officer" | "agent", text: string) {
    if (!text) return;
    const last = this.lines[this.lines.length - 1];
    if (last && last.role === role && !this.breakNext) last.text += text;
    else this.lines.push({ id: ++this.lineId, role, text: text.trimStart() });
    this.breakNext = false;
    this.lines = this.lines.slice(-40);
    this.ev.onTranscript(this.lines.map((l) => ({ ...l })));
  }

  private lineBreak() {
    this.breakNext = true; // the next text starts a new line, even from the same speaker
  }

  setMuted(on: boolean) {
    this.muted = on;
    this.send({ type: on ? "mute" : "unmute" });
  }

  /** The officer tapped a card button during the call: tell the agent what the app replied. */
  reportCardResult(text: string) {
    this.send({ type: "card_result", text: text.slice(0, 600) });
  }

  private send(obj: unknown) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(obj));
  }

  end() {
    if (this.finished && this.status === "ended") return;
    this.finished = true;
    this.set("ending");
    this.send({ type: "end" });
    this.cleanup();
  }

  private fail(code: CallErrorCode, message?: string) {
    if (this.failed) return;
    this.failed = true;
    this.finished = true;
    this.ev.onError(code, CALL_ERROR_TEXT[code] ?? message ?? CALL_ERROR_TEXT.connection_lost);
    this.cleanup("error");
  }

  private cleanup(final: CallStatus = "ended") {
    this.clearPlayback();
    this.node?.port.close();
    this.node?.disconnect();
    this.node = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    void this.micCtx?.close().catch(() => {});
    void this.outCtx?.close().catch(() => {});
    this.micCtx = this.outCtx = null;
    const ws = this.ws;
    this.ws = null;
    if (ws && ws.readyState <= WebSocket.OPEN) {
      ws.onclose = null;
      ws.close();
    }
    if (this.status !== "error") this.set(this.failed ? "error" : final);
  }
}

export { IN_RATE, OUT_RATE };
