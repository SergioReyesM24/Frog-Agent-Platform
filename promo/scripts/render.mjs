import { bundle } from "@remotion/bundler";
import {
  openBrowser,
  renderMedia,
  renderStill,
  selectComposition,
} from "@remotion/renderer";
import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { finalize } from "./finalize.mjs";
const root = fileURLToPath(new URL("../", import.meta.url));
const output = path.resolve(root, "../output");
mkdirSync(output, { recursive: true });
const serveUrl = await bundle({
  entryPoint: path.join(root, "src/index.tsx"),
  publicDir: path.join(root, "public"),
  outDir: path.join(root, "build"),
});
const inputProps = {
  voice: !process.argv.includes("--no-voice"),
  music: !process.argv.includes("--no-music"),
  sfx: !process.argv.includes("--no-sfx"),
};
const browser = await openBrowser("chrome");
try {
  const composition = await selectComposition({
    serveUrl,
    id: "FrogLaunch",
    inputProps,
    puppeteerInstance: browser,
  });
  if (process.argv[2] === "stills") {
    // Keep earlier evidence; a fresh directory also avoids Windows image-viewer locks.
    const dir = path.join(
      output,
      "frames",
      new Date().toISOString().replaceAll(":", "-"),
    );
    mkdirSync(dir, { recursive: true });
    const frames = [
      0, 35, 120, 250, 290, 300, 315, 420, 570, 645, 660, 675, 790, 940, 1005,
      1020, 1035, 1150, 1280, 1365, 1380, 1395, 1510, 1620, 1665, 1680, 1695,
      1735, 1765, 1799,
    ];
    for (const frame of frames) {
      await renderStill({
        serveUrl,
        composition,
        output: path.join(dir, `frame-${String(frame).padStart(4, "0")}.png`),
        frame,
        inputProps,
        puppeteerInstance: browser,
      });
      console.log(`Still ${frame}/1799`);
    }
  } else if (process.argv[2] === "audio") {
    await renderMedia({
      serveUrl,
      composition,
      inputProps,
      codec: "wav",
      outputLocation: path.join(output, "frog-narration-mix.wav"),
      puppeteerInstance: browser,
    });
    console.log("Audio mix rendered from the Remotion timeline.");
  } else {
    let last = -1;
    const began = Date.now();
    await renderMedia({
      serveUrl,
      composition,
      inputProps,
      codec: "h264",
      crf: 17,
      pixelFormat: "yuv420p",
      audioCodec: "aac",
      audioBitrate: "320k",
      outputLocation: path.join(output, "frog-agent-platform.mp4"),
      concurrency: 4,
      puppeteerInstance: browser,
      onProgress: ({ progress }) => {
        const p = Math.floor(progress * 100);
        if (p !== last && p % 5 === 0) {
          last = p;
          console.log(`Render ${p}%`);
        }
      },
    });
    finalize();
    writeFileSync(
      path.join(output, "render-manifest.json"),
      JSON.stringify(
        {
          id: composition.id,
          width: composition.width,
          height: composition.height,
          fps: composition.fps,
          durationInFrames: composition.durationInFrames,
          inputProps,
          renderSeconds: (Date.now() - began) / 1000,
          remotion: "4.0.539",
          mastering:
            "BT.709 limited range; AAC padding trimmed to 60.000 seconds",
        },
        null,
        2,
      ),
    );
  }
} finally {
  await browser.close({ silent: true });
}
