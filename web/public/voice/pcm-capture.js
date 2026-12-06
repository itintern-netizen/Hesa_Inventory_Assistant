// AudioWorklet for the voice call (web/lib/voice/liveCall.ts). Takes mic audio at the context's sample rate,
// cleans it (audio-dsp.js: high-pass, level control with a capped boost, light noise gate, limiter), downsamples
// to 16 kHz, converts to 16-bit little-endian mono PCM and posts small chunks (processorOptions.chunkMs, 20-40 ms;
// default 20 ms = 320 samples) to the main thread at once. Each chunk carries its RMS level after processing
// (level, for the meter) and before it (raw, for the pilot measurements). No other buffering; no audio is stored.
// audio-dsp.js is added to this worklet first (audioWorklet.addModule) and defines globalThis.VoiceAudio.
class PcmCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const po = options?.processorOptions || {};
    const ms = Math.min(40, Math.max(20, Number(po.chunkMs) || 20));
    this.ratio = sampleRate / 16000;
    this.pos = 0; // fractional read position into the incoming stream
    this.out = new Int16Array(Math.round((16000 * ms) / 1000));
    this.n = 0;
    this.sq = 0; // sum of squares for this chunk (level meter)
    this.rawSq = 0; // sum of squares before processing, for this chunk
    this.rawN = 0;
    this.carry = new Float32Array(0);
    this.dsp = new globalThis.VoiceAudio.VoiceDsp({
      sampleRate,
      hpfHz: po.hpfHz ?? 100,
      targetDb: po.targetDb ?? -20,
      maxGainDb: po.maxGainDb ?? 12,
      noiseDb: null,
    });
    this.port.onmessage = (e) => {
      if (e.data && e.data.type === "config") this.dsp.configure(e.data.config || {});
    };
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    const r = this.dsp.process(ch);
    this.rawSq += r.rawRms * r.rawRms * ch.length;
    this.rawN += ch.length;
    const proc = r.out;
    // join the leftover samples with this block
    const buf = new Float32Array(this.carry.length + proc.length);
    buf.set(this.carry, 0);
    buf.set(proc, this.carry.length);
    let pos = this.pos;
    while (pos + this.ratio <= buf.length) {
      // average the source samples this output sample covers (simple low-pass for downsampling)
      const start = Math.floor(pos);
      const end = Math.min(buf.length, Math.floor(pos + this.ratio));
      let sum = 0;
      let count = 0;
      for (let i = start; i < end; i++) {
        sum += buf[i];
        count++;
      }
      const v = Math.max(-1, Math.min(1, count ? sum / count : buf[start]));
      this.sq += v * v;
      this.out[this.n++] = v < 0 ? v * 0x8000 : v * 0x7fff;
      if (this.n === this.out.length) {
        this.port.postMessage({
          pcm: this.out.buffer.slice(0),
          level: Math.sqrt(this.sq / this.n),
          raw: Math.sqrt(this.rawSq / Math.max(1, this.rawN)),
        });
        this.n = 0;
        this.sq = 0;
        this.rawSq = 0;
        this.rawN = 0;
      }
      pos += this.ratio;
    }
    const used = Math.floor(pos);
    this.carry = buf.slice(used);
    this.pos = pos - used;
    return true;
  }
}

registerProcessor("pcm-capture", PcmCapture);
