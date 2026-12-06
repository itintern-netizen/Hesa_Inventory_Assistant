// AudioWorklet for the voice call (web/lib/voice/liveCall.ts). Takes mic audio at the context's
// sample rate, downsamples to 16 kHz, converts to 16-bit little-endian mono PCM and posts ~40 ms
// chunks (640 samples) to the main thread as ArrayBuffers.
class PcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.pos = 0; // fractional read position into the incoming stream
    this.out = new Int16Array(640);
    this.n = 0;
    this.carry = new Float32Array(0);
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    // join the leftover samples with this block
    const buf = new Float32Array(this.carry.length + ch.length);
    buf.set(this.carry, 0);
    buf.set(ch, this.carry.length);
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
      this.out[this.n++] = v < 0 ? v * 0x8000 : v * 0x7fff;
      if (this.n === this.out.length) {
        this.port.postMessage(this.out.buffer.slice(0));
        this.n = 0;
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
