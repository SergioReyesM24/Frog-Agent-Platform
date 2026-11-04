import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
const require = createRequire(import.meta.url);
const root = fileURLToPath(new URL("../", import.meta.url));
const binaries = path.dirname(
  require.resolve("@remotion/compositor-win32-x64-msvc/package.json"),
);
const video = path.resolve(root, "../output/frog-agent-platform.mp4");
const result = JSON.parse(
  execFileSync(
    path.join(binaries, "ffprobe.exe"),
    [
      "-v",
      "error",
      "-count_frames",
      "-show_streams",
      "-show_format",
      "-of",
      "json",
      video,
    ],
    { encoding: "utf8" },
  ),
);
const stream = result.streams.find((s) => s.codec_type === "video");
assert.equal(stream.width, 1920);
assert.equal(stream.height, 1080);
assert.equal(stream.r_frame_rate, "30/1");
assert.equal(Number(stream.nb_read_frames), 1800);
assert.equal(Number(result.format.duration), 60);
assert.equal(stream.codec_name, "h264");
assert.equal(stream.pix_fmt, "yuv420p");
assert.ok(
  result.streams.some(
    (s) => s.codec_type === "audio" && s.codec_name === "aac",
  ),
);
const voice = JSON.parse(
  readFileSync(
    path.join(root, "public/audio/voice-manifest.json"),
    "utf8",
  ).replace(/^\uFEFF/, ""),
);
const cues = JSON.parse(
  readFileSync(path.join(root, "src/narration.json"), "utf8"),
);
assert.equal(voice.length, cues.length);
voice.forEach((v, i) => {
  assert.equal(v.spokenText, cues[i].text);
  assert.equal(v.window, cues[i].durationInFrames / 30);
  assert.ok(v.seconds <= v.window, `Voice ${v.scene} exceeds its window`);
  assert.ok(
    cues[i].from + v.seconds * 30 <= (cues[i + 1]?.from ?? 1800),
    `Voice ${v.scene} overlaps the next cue`,
  );
});
// Decode the actual deliverable, detecting corrupt frames or truncated streams.
execFileSync(
  path.join(binaries, "ffmpeg.exe"),
  [
    "-v",
    "error",
    "-xerror",
    "-i",
    video,
    "-c:v",
    "rawvideo",
    "-c:a",
    "pcm_s16le",
    "-f",
    "null",
    "-",
  ],
  { stdio: "pipe" },
);
const qa = path.resolve(root, "../output/qa");
mkdirSync(qa, { recursive: true });
const heroes = [120, 570, 940, 1330, 1620, 1750];
const boundaries = [
  270, 290, 300, 310, 330, 630, 650, 660, 670, 690, 990, 1010, 1020, 1030, 1050,
  1350, 1370, 1380, 1390, 1410, 1650, 1670, 1680, 1690, 1710,
];
for (const frame of [...heroes, ...boundaries]) {
  execFileSync(path.join(binaries, "ffmpeg.exe"), [
    "-v",
    "error",
    "-y",
    "-ss",
    (frame / 30).toFixed(9),
    "-i",
    video,
    "-frames:v",
    "1",
    path.join(qa, `mp4-${frame}.png`),
  ]);
}
execFileSync(
  "pwsh",
  ["-NoProfile", "-File", path.join(root, "scripts/contact-sheet.ps1")],
  { stdio: "inherit" },
);
execFileSync(path.join(binaries, "ffmpeg.exe"), [
  "-v",
  "error",
  "-y",
  "-ss",
  (1620 / 30).toFixed(9),
  "-i",
  video,
  "-frames:v",
  "1",
  path.resolve(root, "../output/poster.png"),
]);
writeFileSync(
  path.resolve(root, "../output/verification.json"),
  JSON.stringify(
    { video: stream, format: result.format, voice, decodedWithoutErrors: true },
    null,
    2,
  ),
);
console.log(
  "PASS: 1920×1080, 30fps, 1800 frames, 60.000s, H.264 yuv420p + AAC; all frames decoded; complete voice segments.",
);
