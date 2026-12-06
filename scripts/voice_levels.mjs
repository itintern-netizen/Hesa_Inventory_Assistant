#!/usr/bin/env node
// Runs WAV files through the SAME microphone processing as the voice call (web/public/voice/audio-dsp.js:
// high-pass, level control with a capped boost, light noise gate, limiter) and prints the levels before and after.
// Local only: it reads the files and prints. No network, no API, nothing is written or stored.
//
//   node scripts/voice_levels.mjs <folder-with-wav-files>
//   node scripts/voice_levels.mjs <folder> --noise-cal-ms 1200 --hpf 100 --target -20 --max-gain 12
//
// Levels are RMS in dBFS (0 dB = full scale). "Speech blocks" are 20 ms blocks clearly above the background noise.
// The background noise is measured from the first --noise-cal-ms of each file, as the call does before it connects
// (also shown: the quietest 20 % of blocks, for files that start with speech).
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { VoiceDsp, estimateNoiseDb, speechLevels, DB } = require("../web/public/voice/audio-dsp.js");

const args = process.argv.slice(2);
const dir = args.find((a) => !a.startsWith("--"));
const opt = (name, def) => {
  const i = args.indexOf("--" + name);
  return i >= 0 && args[i + 1] !== undefined ? Number(args[i + 1]) : def;
};
if (!dir || !fs.existsSync(dir) || !fs.statSync(dir).isDirectory()) {
  console.error("Usage: node scripts/voice_levels.mjs <folder-with-wav-files> [--noise-cal-ms 1200] [--hpf 100] [--target -20] [--max-gain 12]");
  process.exit(2);
}
const cfg = { hpfHz: opt("hpf", 100), targetDb: opt("target", -20), maxGainDb: opt("max-gain", 12) };
const calMs = opt("noise-cal-ms", 1200);

function readWav(file) {
  const b = fs.readFileSync(file);
  if (b.toString("ascii", 0, 4) !== "RIFF" || b.toString("ascii", 8, 12) !== "WAVE") throw new Error("not a WAV file");
  let pos = 12, fmt = null, data = null;
  while (pos + 8 <= b.length) {
    const id = b.toString("ascii", pos, pos + 4), size = b.readUInt32LE(pos + 4), body = pos + 8;
    if (id === "fmt ") fmt = { tag: b.readUInt16LE(body), ch: b.readUInt16LE(body + 2), rate: b.readUInt32LE(body + 4), bits: b.readUInt16LE(body + 14) };
    if (id === "data") { data = b.subarray(body, Math.min(b.length, body + size)); break; }
    pos = body + size + (size % 2);
  }
  if (!fmt || !data) throw new Error("no fmt or data chunk");
  const isFloat = fmt.tag === 3;
  if (!(fmt.tag === 1 || fmt.tag === 3 || fmt.tag === 0xfffe)) throw new Error("unsupported WAV format " + fmt.tag);
  const bytes = fmt.bits / 8, frames = Math.floor(data.length / (bytes * fmt.ch));
  const x = new Float32Array(frames);
  for (let i = 0; i < frames; i++) {
    let s = 0;
    for (let c = 0; c < fmt.ch; c++) {                                  // mix to mono
      const o = (i * fmt.ch + c) * bytes;
      s += isFloat ? data.readFloatLE(o)
        : fmt.bits === 16 ? data.readInt16LE(o) / 32768
        : fmt.bits === 24 ? data.readIntLE(o, 3) / 8388608
        : fmt.bits === 32 ? data.readInt32LE(o) / 2147483648
        : (data[o] - 128) / 128;
    }
    x[i] = s / fmt.ch;
  }
  return { x, rate: fmt.rate };
}

const BLOCK = 128;                                                      // the AudioWorklet's block size
function blocksOf(x, rate, cfgDsp) {
  const dsp = new VoiceDsp({ sampleRate: rate, ...cfgDsp });
  const res = [];
  for (let i = 0; i + BLOCK <= x.length; i += BLOCK) res.push(dsp.process(x.subarray(i, i + BLOCK)));
  return res;
}
const fmtDb = (v) => (v === null || v === undefined ? "n/a" : v.toFixed(1) + " dBFS");

const files = fs.readdirSync(dir).filter((f) => /\.wav$/i.test(f)).sort();
if (!files.length) { console.error("No .wav files in " + dir); process.exit(1); }
console.log(`Processing: high-pass ${cfg.hpfHz} Hz, target ${cfg.targetDb} dBFS, max boost ${cfg.maxGainDb} dB, noise measured over the first ${calMs} ms\n`);
for (const f of files) {
  let w;
  try { w = readWav(path.join(dir, f)); } catch (e) { console.log(`${f}: skipped (${e.message})\n`); continue; }
  const blk = Math.round((w.rate * 0.02) / BLOCK) || 1;                 // blocks per ~20 ms
  const group = (arr, pick) => { const out = []; for (let i = 0; i + blk <= arr.length; i += blk) { let s = 0; for (let k = 0; k < blk; k++) s += pick(arr[i + k]) ** 2; out.push(Math.sqrt(s / blk)); } return out; };
  // pass 1: the raw levels (no gain), to measure the background noise like the call does
  const pre = blocksOf(w.x, w.rate, { ...cfg, maxGainDb: 0, noiseDb: null });
  const rawChunks = group(pre, (r) => r.rawRms);
  const calChunks = rawChunks.slice(0, Math.max(1, Math.round(calMs / 20)));
  const noiseCal = calMs > 0 ? estimateNoiseDb(calChunks) : null;
  const noiseQuiet = estimateNoiseDb(rawChunks.slice().sort((a, b) => a - b).slice(0, Math.max(1, Math.floor(rawChunks.length * 0.2))));
  // pass 2: the real processing, with the measured noise
  const res = blocksOf(w.x, w.rate, { ...cfg, noiseDb: noiseCal });
  const inC = group(res, (r) => r.rawRms), outC = group(res, (r) => r.outRms);
  const floorDb = (noiseCal ?? noiseQuiet ?? -60) + 6;
  const voiced = inC.map((v, i) => i).filter((i) => DB(inC[i]) > Math.max(floorDb, -60));
  const before = speechLevels(voiced.map((i) => DB(inC[i]))), after = speechLevels(voiced.map((i) => DB(outC[i])));
  let peakIn = 0, peakOut = 0, limited = 0, gmin = 99, gmax = -99;
  for (let i = 0; i < res.length; i++) {
    gmin = Math.min(gmin, res[i].gainDb); gmax = Math.max(gmax, res[i].gainDb);
  }
  const wavePeak = (arr) => arr.reduce((m, v) => Math.max(m, Math.abs(v)), 0);
  peakIn = wavePeak(w.x);
  const outAll = []; for (const r of res) for (const v of r.out) outAll.push(v);
  peakOut = wavePeak(outAll); limited = outAll.filter((v) => Math.abs(v) >= 0.9).length;
  console.log(`${f}  (${(w.x.length / w.rate).toFixed(1)} s, ${w.rate} Hz)`);
  console.log(`  background noise : ${fmtDb(noiseCal)} (first ${calMs} ms)   quietest 20% of blocks: ${fmtDb(noiseQuiet)}`);
  console.log(`  speech blocks    : ${voiced.length} of ${inC.length}`);
  console.log(`  input level      : avg ${fmtDb(before.avgDb)}   lowest ${fmtDb(before.lowestDb)}   peak ${fmtDb(DB(peakIn))}`);
  console.log(`  after processing : avg ${fmtDb(after.avgDb)}   lowest ${fmtDb(after.lowestDb)}   peak ${fmtDb(DB(peakOut))}`);
  console.log(`  level control    : gain ${gmin.toFixed(1)} to ${gmax.toFixed(1)} dB; samples in the limiter's soft knee: ${((limited / Math.max(1, outAll.length)) * 100).toFixed(2)} %`);
  if (noiseCal !== null && noiseCal >= opt("noisy-db", -42)) console.log(`  note             : background is loud (>= ${opt("noisy-db", -42)} dBFS): the call would switch to noisy place mode`);
  console.log();
}
