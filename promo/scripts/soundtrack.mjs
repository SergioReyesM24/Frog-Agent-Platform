import { mkdirSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
const dir = fileURLToPath(new URL("../public/audio/", import.meta.url));
mkdirSync(dir, { recursive: true });
const rate = 48000,
  seconds = 60,
  n = rate * seconds;
const tau = Math.PI * 2;
const smooth = (x) => Math.max(0, Math.min(1, x));
function wav(name, sample) {
  const out = Buffer.alloc(44 + n * 4);
  out.write("RIFF", 0);
  out.writeUInt32LE(out.length - 8, 4);
  out.write("WAVEfmt ", 8);
  out.writeUInt32LE(16, 16);
  out.writeUInt16LE(1, 20);
  out.writeUInt16LE(2, 22);
  out.writeUInt32LE(rate, 24);
  out.writeUInt32LE(rate * 4, 28);
  out.writeUInt16LE(4, 32);
  out.writeUInt16LE(16, 34);
  out.write("data", 36);
  out.writeUInt32LE(n * 4, 40);
  let peak = 0;
  for (let i = 0; i < n; i++) {
    const t = i / rate;
    const [l, r] = sample(t);
    const fade = smooth(t / 2.2) * smooth((59.95 - t) / 1.8);
    for (const [ch, v] of [
      [0, l],
      [1, r],
    ]) {
      const s = v * fade;
      peak = Math.max(peak, Math.abs(s));
      out.writeInt16LE(
        Math.round(Math.max(-1, Math.min(1, s)) * 32767),
        44 + i * 4 + ch * 2,
      );
    }
  }
  writeFileSync(dir + name, out);
  console.log(`${name}: 60s stereo PCM 48kHz, peak ${peak.toFixed(3)}`);
}
// Original score: E minor / C major / G major / D suspended. No samples.
const chords = [
  [164.8138, 246.9417, 369.9944],
  [130.8128, 195.9977, 293.6648],
  [195.9977, 293.6648, 440],
  [146.8324, 220, 329.6276],
];
function pad(t, ch) {
  let value = 0;
  for (let k = 0; k < 4; k++) {
    const start = k * 12;
    const cycle = (t - start + 48) % 48;
    const env = smooth(cycle / 2) * smooth((13 - cycle) / 2);
    if (env <= 0) continue;
    chords[k].forEach((hz, j) => {
      value +=
        env *
        (Math.sin(tau * hz * t + ch * 0.12) +
          0.25 * Math.sin(tau * (hz * 1.002) * t + j)) *
        0.012;
    });
  }
  return value;
}
wav("music.wav", (t) => {
  const beat = t % 0.75;
  const note = [329.6276, 493.8833, 587.3295, 739.9888][
    Math.floor(t / 0.75) % 4
  ];
  const pluck = Math.sin(tau * note * beat) * Math.exp(-beat * 10) * 0.014;
  const bass =
    Math.sin(((tau * chords[Math.floor(t / 12) % 4][0]) / 2) * t) *
    0.022 *
    (0.8 + 0.2 * Math.sin((tau * t) / 0.75));
  return [pad(t, 0) + pluck + bass, pad(t, 1) + pluck * 0.7 + bass];
});
const cues = [
  1.6, 3.5, 8.5, 10, 13.4, 17, 21.6, 22, 25.5, 26.7, 27.9, 29, 33.7, 34, 37,
  40.5, 42.3, 45.8, 46, 49.5, 52, 55.9, 56, 57.3,
];
wav("sfx.wav", (t) => {
  let v = 0;
  for (const at of cues) {
    const d = t - at;
    if (d < 0 || d > 0.7) continue;
    v +=
      (Math.sin(tau * (620 * d + 250 * d * d)) * 0.034 +
        Math.sin(tau * 1240 * d) * 0.012) *
      Math.exp(-d * 9) *
      smooth(d / 0.018);
  }
  return [v, v * 0.9];
});
