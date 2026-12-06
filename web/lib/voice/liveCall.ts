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

/** Audio settings from the server (app/config.py, via /api/voice/status). */
export type AudioConfig = {
  hpf_hz: number;
  alc_target_db: number;
  alc_max_gain_db: number;
  noise_cal_ms: number;
  noisy_auto_db: number;
  barge_db: number;
  barge_ms: number;
  capture_ms: number;
};
/** off: normal; chosen: the officer picked "Noisy place"; auto: switched on because the measured background was loud. */
export type NoisyMode = "off" | "chosen" | "auto";
export const CANT_HEAR_TEXT = "I can't hear you well. Please move the mic closer or speak a little louder.";

const dbOf = (v: number) => 20 * Math.log10(Math.max(v, 1e-9));

export type TranscriptLine = { id: number; role: "officer" | "agent"; text: string };

export type CallEvents = {
  onStatus: (s: CallStatus) => void;
  onTranscript: (lines: TranscriptLine[]) => void;
  onReply: (asked: string, reply: ChatReply) => void;
  onError: (code: CallErrorCode, message: string) => void;
  onNote: (text: string) => void;
  /** Mic level 0-1, about 10 times a second (on-screen meter). */
  onLevel?: (level: number) => void;
  /** Speech could not be understood twice: show CANT_HEAR_TEXT for a few seconds. */
  onNoisy?: () => void;
  /** Noisy place mode for this call (chosen before the call, or switched on by the measured background noise). */
  onNoisyMode?: (mode: NoisyMode) => void;
};

const RECONNECT_TRIES = 2;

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
  private captureMs = 20;
  private src: MediaStreamAudioSourceNode | null = null;
  private turnPlayed = false; // the first reply audio of this turn has been reported as played
  private tries = 0; // reconnect attempts since the last good connection
  private levelAt = 0;
  private levelMax = 0;
  private noiseDb: number | null = null; // background noise measured before the call connects (dBFS)
  private noisyMode: NoisyMode = "off";
  private calLevels: number[] | null = null; // raw chunk levels while the background is measured
  private voicedDb: number[] = []; // raw level (dBFS) of the chunks that held speech: pilot measurement
  private held: ArrayBuffer[] = []; // while the assistant talks: the last chunks, sent once the officer is clearly speaking
  private loud = 0;
  private barging = false;
  private statsTimer: ReturnType<typeof setInterval> | null = null;

  constructor(
    private language: CallLanguage,
    private noisyChoice: boolean,
    private audio: AudioConfig | null,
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
      this.stream = await this.openMic();
    } catch (e) {
      const name = (e as DOMException)?.name;
      return this.fail(name === "NotFoundError" || name === "OverconstrainedError" ? "no_mic" : "mic_denied");
    }
    if (this.finished) return this.cleanup();
    try {
      this.outCtx = new AudioContext({ sampleRate: OUT_RATE });
      // The mic context runs at the device's own rate (headsets and Bluetooth mics often use 16 or
      // 8 kHz); the worklet converts to 16 kHz. Forcing a rate here can fail on Bluetooth devices.
      this.micCtx = new AudioContext();
      await this.micCtx.audioWorklet.addModule("/voice/audio-dsp.js"); // the processing, shared with scripts/voice_levels.mjs
      await this.micCtx.audioWorklet.addModule("/voice/pcm-capture.js");
    } catch {
      return this.fail("unsupported");
    }
    this.ensureNode();
    await this.measureNoise();
    if (this.finished) return this.cleanup();
    this.connect(false);
  }

  /** The capture node: cleans the mic audio (high-pass, level control, light gate, limiter) and posts 20 ms chunks. */
  private ensureNode() {
    if (this.node || !this.micCtx || !this.stream) return;
    const a = this.audio;
    this.captureMs = a?.capture_ms ?? this.captureMs;
    const node = new AudioWorkletNode(this.micCtx, "pcm-capture", {
      processorOptions: {
        chunkMs: this.captureMs,
        hpfHz: a?.hpf_hz ?? 100,
        targetDb: a?.alc_target_db ?? -20,
        maxGainDb: a?.alc_max_gain_db ?? 12,
      },
    });
    node.port.onmessage = (e: MessageEvent<{ pcm: ArrayBuffer; level: number; raw: number }>) => {
      const { pcm, level, raw } = e.data;
      if (this.calLevels) return void this.calLevels.push(raw); // measuring the background: nothing is sent yet
      this.track(raw);
      this.forward(pcm, level);
      this.level(this.muted ? 0 : level);
    };
    this.node = node;
    this.attachMic();
  }

  /** Listen to the background for the first second or so (the officer stays quiet), before the call connects. */
  private async measureNoise() {
    const ms = this.audio?.noise_cal_ms ?? 0;
    if (ms > 0 && this.micCtx) {
      void this.micCtx.resume();
      this.ev.onNote("Measuring background noise… stay quiet for a moment");
      this.calLevels = [];
      await new Promise((r) => setTimeout(r, ms));
      const levels = (this.calLevels ?? []).filter((v) => v >= 0);
      this.calLevels = null;
      this.ev.onNote("");
      if (levels.length >= 5) {
        const v = levels.slice().sort((x, y) => x - y);
        this.noiseDb = Math.max(-90, dbOf(v[Math.min(v.length - 1, Math.floor(v.length * 0.75))]));
        this.node?.port.postMessage({ type: "config", config: { noiseDb: this.noiseDb } }); // light noise gate
      }
    }
    this.noisyMode = this.noisyChoice ? "chosen" : this.noiseDb !== null && this.noiseDb >= (this.audio?.noisy_auto_db ?? -42) ? "auto" : "off";
    this.ev.onNoisyMode?.(this.noisyMode);
    console.info("[voice] background noise", this.noiseDb === null ? "not measured" : `${this.noiseDb.toFixed(1)} dBFS`, "noisy mode", this.noisyMode);
  }

  /** Level of a chunk that held speech (clearly above the background), for the pilot's average and lowest level. */
  private track(raw: number) {
    const db = dbOf(raw);
    if (db > Math.max((this.noiseDb ?? -60) + 6, -60) && this.voicedDb.length < 20000) this.voicedDb.push(db);
  }

  /** Send a mic chunk. While the assistant is talking, only a louder voice that lasts (barge_db for barge_ms) is let
   *  through, so bot sound leaking into the mic or a passing vehicle does not stop it; until then silence is sent
   *  (the stream stays continuous). The chunks just before are kept and sent first, so no word is cut off. */
  private forward(pcm: ArrayBuffer, level: number) {
    const ws = this.ws;
    if (this.muted || ws?.readyState !== WebSocket.OPEN) return;
    if (this.status !== "speaking") {
      this.barging = false;
      this.loud = 0;
      this.held = [];
      return ws.send(pcm);
    }
    if (this.barging) return ws.send(pcm);
    const need = Math.max(1, Math.round((this.audio?.barge_ms ?? 200) / this.captureMs));
    this.held.push(pcm);
    if (this.held.length > need + 2) this.held.shift();
    this.loud = dbOf(level) >= (this.audio?.barge_db ?? -32) ? this.loud + 1 : Math.max(0, this.loud - 1);
    if (this.loud >= need) {
      this.barging = true;
      for (const h of this.held) ws.send(h);
      this.held = [];
      return;
    }
    ws.send(new ArrayBuffer(pcm.byteLength)); // silence
  }

  private sendStats() {
    const lv = this.voicedDb;
    const o: Record<string, number | string> = { type: "stats" };
    if (lv.length) {
      const v = lv.slice().sort((a, b) => a - b);
      o.avg_level_db = Math.round((lv.reduce((s, x) => s + x, 0) / lv.length) * 10) / 10;
      o.min_level_db = Math.round(v[Math.floor(v.length * 0.05)] * 10) / 10; // 5th percentile: "lowest" without one stray block
    }
    if (this.noiseDb !== null) o.noise_db = Math.round(this.noiseDb * 10) / 10;
    this.send(o);
  }

  /** Mono mic with the browser's echo cancellation, noise suppression and gain control. Only "ideal"
   *  values, so headsets and Bluetooth mics that lack a feature still open. */
  private async openMic() {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: { ideal: true },
        noiseSuppression: { ideal: true },
        autoGainControl: { ideal: true },
        channelCount: { ideal: 1 },
      },
    });
    const track = stream.getAudioTracks()[0];
    // A Bluetooth headset that disconnects or switches profile ends the track: take the new default mic.
    if (track) track.onended = () => void this.replaceMic();
    return stream;
  }

  private async replaceMic() {
    if (this.finished) return;
    try {
      const stream = await this.openMic();
      if (this.finished) return stream.getTracks().forEach((t) => t.stop());
      this.stream?.getTracks().forEach((t) => t.stop());
      this.stream = stream;
      if (this.node) this.attachMic();
      this.reportMic();
    } catch {
      this.fail("no_mic");
    }
  }

  private connect(resume: boolean) {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const noisy = this.noisyMode !== "off" ? "&noisy=1" : "";
    const noise = this.noiseDb !== null ? `&noise=${this.noiseDb.toFixed(1)}` : "";
    const ws = new WebSocket(
      `${proto}//${location.host}/api/voice/ws?lang=${encodeURIComponent(this.language)}${resume ? "&resume=1" : ""}${noisy}${noise}`,
    );
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onmessage = (m) => this.onMessage(m);
    ws.onclose = () => {
      if (this.ws !== ws) return;
      if (!this.finished && !this.failed) this.reconnect();
      else this.cleanup();
    };
    ws.onerror = () => {
      /* onclose follows */
    };
  }

  /** The connection dropped: try again, continuing the same conversation. Nothing is booked without a
   *  fresh read-back and yes after reconnecting; the server never books the same quote twice. */
  private reconnect() {
    if (this.tries >= RECONNECT_TRIES || !navigator.onLine) return this.fail("connection_lost");
    this.tries++;
    this.ws = null;
    this.clearPlayback();
    this.ev.onNote("Reconnecting…");
    this.set("connecting");
    setTimeout(() => {
      if (!this.finished && !this.failed) this.connect(true);
    }, 800 * this.tries);
  }

  /** Begin sending mic audio (after the server says it is ready). */
  private startMic() {
    if (!this.micCtx || !this.stream) return;
    this.ensureNode();
    if (!this.statsTimer) this.statsTimer = setInterval(() => this.sendStats(), 5000);
    void this.micCtx.resume();
    void this.outCtx?.resume();
    this.reportMic();
  }

  private attachMic() {
    if (!this.micCtx || !this.stream || !this.node) return;
    this.src?.disconnect();
    this.src = this.micCtx.createMediaStreamSource(this.stream);
    this.src.connect(this.node);
  }

  /** Log what the browser actually applied (console and server log). No audio, no device names. */
  private reportMic() {
    const track = this.stream?.getAudioTracks()[0];
    if (!track) return;
    const s = track.getSettings();
    const applied = {
      echoCancellation: s.echoCancellation ?? null,
      noiseSuppression: s.noiseSuppression ?? null,
      autoGainControl: s.autoGainControl ?? null,
      sampleRate: s.sampleRate ?? this.micCtx?.sampleRate ?? null,
      channelCount: s.channelCount ?? null,
      hpfHz: this.audio?.hpf_hz ?? 100,
      alcTargetDb: this.audio?.alc_target_db ?? -20,
      alcMaxGainDb: this.audio?.alc_max_gain_db ?? 12,
      noiseCalMs: this.audio?.noise_cal_ms ?? 0,
    };
    console.info("[voice] mic applied", applied);
    this.send({ type: "mic", settings: applied });
  }

  /** Peak level over ~100 ms, for the meter. */
  private level(v: number) {
    this.levelMax = Math.max(this.levelMax, v);
    const now = performance.now();
    if (now - this.levelAt < 100) return;
    this.levelAt = now;
    this.ev.onLevel?.(Math.min(1, this.levelMax * 4)); // speech RMS is usually under 0.25
    this.levelMax = 0;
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
        if (typeof data.capture_ms === "number") this.captureMs = data.capture_ms;
        if (this.tries) this.ev.onNote(data.resumed ? "" : "Reconnected. Please repeat your last request.");
        this.tries = 0;
        this.set("listening");
        this.startMic();
        break;
      case "checking":
        this.ev.onNote("Checking…");
        break;
      case "noisy":
        this.ev.onNoisy?.();
        break;
      case "timing":
        console.info("[voice] turn timing (ms after you stopped speaking)", data);
        break;
      case "transcript":
        this.addText(data.role as "officer" | "agent", String(data.text ?? ""));
        break;
      case "interrupted":
        this.clearPlayback(); // barge-in: the officer spoke over the agent
        this.turnPlayed = false;
        break;
      case "turn_complete":
        this.lineBreak();
        this.turnPlayed = false;
        break;
      case "reply":
        this.ev.onNote("");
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
    const at = Math.max(ctx.currentTime + 0.01, this.nextStart);
    src.start(at);
    if (!this.turnPlayed) {
      // Report when the first audio of this reply actually starts playing (server timing log).
      this.turnPlayed = true;
      this.ev.onNote("");
      setTimeout(() => this.send({ type: "played" }), Math.max(0, (at - ctx.currentTime) * 1000));
    }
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
    this.sendStats();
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
    if (this.statsTimer) clearInterval(this.statsTimer);
    this.statsTimer = null;
    this.clearPlayback();
    this.node?.port.close();
    this.node?.disconnect();
    this.node = null;
    this.src?.disconnect();
    this.src = null;
    this.ev.onLevel?.(0);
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
