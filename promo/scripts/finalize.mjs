import { execFileSync } from "node:child_process";
import { renameSync, unlinkSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
const require = createRequire(import.meta.url);
const binaries = path.dirname(
  require.resolve("@remotion/compositor-win32-x64-msvc/package.json"),
);
const output = fileURLToPath(new URL("../../output/", import.meta.url));
export function finalize() {
  const original = path.join(output, "frog-agent-platform.mp4");
  const final = path.join(output, "frog-agent-platform-finalizing.mp4");
  // Chromium supplies full-range imagery. Convert explicitly to broadcast BT.709
  // and trim AAC padding so the container, not only the video track, is 60.000s.
  execFileSync(
    path.join(binaries, "ffmpeg.exe"),
    [
      "-v",
      "error",
      "-y",
      "-i",
      original,
      "-vf",
      "scale=in_range=pc:out_range=tv:out_color_matrix=bt709",
      "-c:v",
      "libx264",
      "-preset",
      "medium",
      "-crf",
      "16",
      "-pix_fmt",
      "yuv420p",
      "-color_range",
      "tv",
      "-colorspace",
      "bt709",
      "-color_primaries",
      "bt709",
      "-color_trc",
      "bt709",
      "-af",
      "atrim=duration=60",
      "-c:a",
      "aac",
      "-b:a",
      "320k",
      "-t",
      "60",
      "-movflags",
      "+faststart",
      final,
    ],
    { stdio: "inherit" },
  );
  unlinkSync(original);
  renameSync(final, original);
}
if (
  process.argv[1] &&
  path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
)
  finalize();
