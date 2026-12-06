// Microphone processing for the voice call, in plain JavaScript with no dependencies, so the SAME code runs
//   - in the browser's AudioWorklet (web/public/voice/pcm-capture.js loads this file first), and
//   - offline in scripts/voice_levels.mjs (WAV files through this exact processing, no network, no API).
// Steps per block, in this order:
//   1. high-pass filter (about 100 Hz, 2nd order Butterworth): removes rumble, wind thump and traffic hum
//   2. automatic level control: lifts soft speech towards a target level, with the boost capped (default +12 dB);
//      it follows speech only (not the background noise), reduces loud speech quickly and lifts slowly
//   3. light noise gate: once the background noise is measured, blocks near that level are turned down by at most
//      6 dB (never muted), with a hold time, so short words such as "haan" or a number always get through
//   4. limiter: a soft knee at 0.9 and a hard stop at 1.0, so a loud voice or a bang never clips
// Levels are RMS in dBFS (0 dB = full scale). Nothing is stored; nothing is sent anywhere.
(function (root) {
  const DB = (x) => 20 * Math.log10(Math.max(x, 1e-9));
  const LIN = (db) => Math.pow(10, db / 20);

  class VoiceDsp {
    /** opts: sampleRate (Hz of the samples given to process), hpfHz, targetDb, maxGainDb, noiseDb (null = unknown) */
    constructor(opts) {
      this.sr = opts.sampleRate;
      this.configure(opts);
      this.x1 = this.x2 = this.y1 = this.y2 = 0;       // filter memory
      this.gain = 1;                                   // current level-control gain
      this.gate = 1;                                   // current gate gain
      this.hold = 0;                                   // gate hold, in blocks of samples left
      this.env = 0;                                    // speech level (RMS) the level control follows
    }

    configure(o) {
      if (o.hpfHz !== undefined) this.hpfHz = Math.max(20, Math.min(300, o.hpfHz));
      if (o.targetDb !== undefined) this.target = LIN(o.targetDb);
      if (o.maxGainDb !== undefined) this.maxGain = LIN(Math.max(0, Math.min(24, o.maxGainDb)));
      if (o.noiseDb !== undefined) this.noise = o.noiseDb === null ? null : LIN(o.noiseDb);
      // second-order Butterworth high-pass (RBJ cookbook), Q = 1/sqrt(2)
      const w0 = (2 * Math.PI * this.hpfHz) / this.sr, cos = Math.cos(w0), alpha = Math.sin(w0) / (2 * Math.SQRT1_2);
      const a0 = 1 + alpha;
      this.b0 = (1 + cos) / 2 / a0;
      this.b1 = -(1 + cos) / a0;
      this.b2 = (1 + cos) / 2 / a0;
      this.a1 = (-2 * cos) / a0;
      this.a2 = (1 - alpha) / a0;
    }

    /** Process one block (any length). Returns {out: Float32Array, rawRms, outRms, gainDb}. */
    process(x) {
      const n = x.length, out = new Float32Array(n);
      let rawSq = 0, hpSq = 0;
      const hp = new Float32Array(n);
      for (let i = 0; i < n; i++) {
        const v = x[i];
        rawSq += v * v;
        const y = this.b0 * v + this.b1 * this.x1 + this.b2 * this.x2 - this.a1 * this.y1 - this.a2 * this.y2;
        this.x2 = this.x1; this.x1 = v; this.y2 = this.y1; this.y1 = y;
        hp[i] = y;
        hpSq += y * y;
      }
      const rawRms = Math.sqrt(rawSq / Math.max(1, n)), rms = Math.sqrt(hpSq / Math.max(1, n));
      const blockSec = n / this.sr;
      // speech present: clearly above the measured noise (or above a fixed floor while the noise is unknown)
      const floor = this.noise !== null && this.noise !== undefined ? this.noise * 1.8 : LIN(-50);
      const speech = rms > floor;
      let gTarget;
      if (speech) {
        this.env = this.env === 0 ? rms : this.env + (rms - this.env) * (rms > this.env ? 0.5 : 0.1);
        gTarget = Math.min(this.maxGain, Math.max(0.5, this.target / Math.max(this.env, 1e-6)));
      } else {
        gTarget = 1 + (this.gain - 1) * 0.98;          // no speech: drift back to unity, never boost the noise
      }
      // reductions are fast (a shout), lifts are slow (about half a second)
      const k = gTarget < this.gain ? 0.5 : Math.min(1, blockSec / 0.5);
      const g0 = this.gain, g1 = g0 + (gTarget - g0) * k;
      this.gain = g1;
      // light gate: blocks at the noise level are turned down by at most 6 dB; speech opens it at once
      let gateT = 1;
      if (this.noise !== null && this.noise !== undefined) {
        if (rms > this.noise * 1.3) this.hold = Math.round(0.25 / Math.max(blockSec, 1e-4));
        else if (this.hold > 0) this.hold--;
        else gateT = 0.5;
      }
      const t0 = this.gate, t1 = gateT > t0 ? gateT : t0 + (gateT - t0) * Math.min(1, blockSec / 0.1);
      this.gate = t1;
      let outSq = 0;
      for (let i = 0; i < n; i++) {
        const f = (i + 1) / n;
        let y = hp[i] * (g0 + (g1 - g0) * f) * (t0 + (t1 - t0) * f);
        const a = Math.abs(y);
        if (a > 0.9) y = Math.sign(y) * Math.min(1, 0.9 + 0.1 * Math.tanh((a - 0.9) / 0.1));   // soft knee, then hard stop
        out[i] = y;
        outSq += y * y;
      }
      return { out, rawRms, outRms: Math.sqrt(outSq / Math.max(1, n)), gainDb: DB(g1) };
    }
  }

  /** Background noise from block RMS values measured while nobody is speaking: the 75th percentile, in dBFS. */
  function estimateNoiseDb(rmsValues) {
    if (!rmsValues.length) return null;
    const v = rmsValues.slice().sort((a, b) => a - b);
    return Math.max(-90, DB(v[Math.min(v.length - 1, Math.floor(v.length * 0.75))]));
  }

  /** Average and lowest (5th percentile) level of the blocks that held speech, in dBFS; null with no speech. */
  function speechLevels(levelsDb) {
    if (!levelsDb.length) return { avgDb: null, lowestDb: null };
    const v = levelsDb.slice().sort((a, b) => a - b);
    const avg = levelsDb.reduce((s, x) => s + x, 0) / levelsDb.length;
    return { avgDb: Math.round(avg * 10) / 10, lowestDb: Math.round(v[Math.floor(v.length * 0.05)] * 10) / 10 };
  }

  const api = { VoiceDsp, estimateNoiseDb, speechLevels, DB, LIN };
  root.VoiceAudio = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
