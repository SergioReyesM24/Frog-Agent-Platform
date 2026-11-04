import React from "react";
import {
  AbsoluteFill,
  Audio,
  Sequence,
  interpolate,
  staticFile,
  useCurrentFrame,
} from "remotion";
import { C, clamp, scenes, tween } from "./design";
import { AnimatedTitle, Mono } from "./components";
import {
  AgentScene,
  EvaluationScene,
  BrandScene,
  RepositoryAnalysisScene,
  TaskScene,
  ReviewScene,
} from "./scenes";
import { SceneTransition } from "./SceneTransition";
import narration from "./narration.json";
import "@fontsource/inter/latin-400.css";
import "@fontsource/lora/latin-400.css";
import "@fontsource/inter/latin-500.css";
import "@fontsource/inter/latin-600.css";
import "@fontsource/jetbrains-mono/latin-400.css";

export type FilmProps = { voice: boolean; music: boolean; sfx: boolean };
const content = [
  TaskScene,
  AgentScene,
  ReviewScene,
  EvaluationScene,
  RepositoryAnalysisScene,
  BrandScene,
];

const Atmosphere: React.FC = () => (
  <>
    <AbsoluteFill style={{ background: C.bg }} />
    <div
      style={{
        position: "absolute",
        left: 96,
        right: 96,
        top: 64,
        height: 1,
        background: "#FFFFFF12",
      }}
    />
    <div
      style={{
        position: "absolute",
        left: 96,
        top: 74,
        width: 32,
        height: 3,
        background: C.sand,
      }}
    />
  </>
);

const WorkflowRail: React.FC<{ f: number }> = ({ f }) => {
  const progress = interpolate(
    f,
    [60, 300, 660, 1020, 1380, 1680],
    [0, 1, 2, 3, 4, 5],
    clamp,
  );
  const labels = [
    "TICKETS",
    "AGENTES",
    "REVISIÓN DE PR",
    "EVALUACIÓN",
    "ANÁLISIS",
    "TU EMPRESA",
  ];
  return (
    <div
      style={{
        position: "absolute",
        left: 180,
        right: 180,
        top: 967,
        opacity: tween(f, 95, 135) * (1 - tween(f, 1660, 1698)),
      }}
    >
      <div
        style={{
          position: "absolute",
          top: 0,
          left: 20,
          right: 20,
          height: 1,
          background: "#91A5BD33",
        }}
      />
      <div
        style={{
          position: "absolute",
          top: 0,
          left: 20,
          width: (1480 * progress) / 5,
          height: 1,
          background: C.green,
        }}
      />
      {labels.map((s, i) => (
        <div
          key={s}
          style={{ position: "absolute", left: 20 + i * 296, top: -5 }}
        >
          <div
            style={{
              width: 11,
              height: 11,
              borderRadius: "50%",
              background: progress >= i ? C.green : "#45474B",
              border: "1px solid #656B75",
            }}
          />
          <Mono
            style={{
              position: "absolute",
              top: 28,
              left: -63,
              width: 140,
              textAlign: "center",
              color: progress >= i ? C.green : "#979993",
              fontSize: 13,
              letterSpacing: 1.1,
            }}
          >
            {s}
          </Mono>
        </div>
      ))}
    </div>
  );
};

const Signal: React.FC<{ f: number }> = ({ f }) => {
  // One continuous trajectory, including the dark bridges between scenes.
  const frames = [
    0, 38, 92, 235, 300, 355, 490, 635, 680, 790, 900, 1020, 1120, 1280, 1380,
    1510, 1640, 1715, 1799,
  ];
  const xs = [
    960, 960, 925, 1145, 620, 315, 765, 1440, 330, 835, 1070, 1040, 745, 1170,
    1730, 1640, 960, 960, 960,
  ];
  const ys = [
    540, 540, 540, 540, 469, 469, 505, 548, 430, 545, 545, 560, 560, 560, 450,
    602, 540, 535, 535,
  ];
  const x = interpolate(f, frames, xs, clamp),
    y = interpolate(f, frames, ys, clamp);
  const intensity = tween(f, 0, 22) * (1 - tween(f, 1700, 1735));
  return (
    <div
      style={{
        position: "absolute",
        left: x - 7,
        top: y - 7,
        width: 14,
        height: 14,
        borderRadius: "50%",
        background: C.green,
        opacity: intensity,
        border: "2px solid #101112",
        pointerEvents: "none",
      }}
    ></div>
  );
};

export const Film: React.FC<FilmProps> = ({ voice, music, sfx }) => {
  const f = useCurrentFrame();
  return (
    <AbsoluteFill
      style={{
        background: C.bg,
        color: C.white,
        fontFamily: "Inter, sans-serif",
        overflow: "hidden",
      }}
    >
      <Atmosphere />
      <div
        style={{
          position: "absolute",
          right: 96,
          top: 100,
          fontSize: 16,
          letterSpacing: 1,
          color: C.gray,
          opacity: tween(f, 70, 100) * (1 - tween(f, 1660, 1690)),
        }}
      >
        FROG <span style={{ color: C.green }}>/</span> AGENT PLATFORM
      </div>
      {scenes.map((s, i) => {
        const local = f - s.start;
        const duration = s.end - s.start;
        if (local < -18 || local > duration + 18) return null;
        const opacity =
          tween(local, i === 0 ? 38 : 7, i === 0 ? 80 : 33) *
          (1 - tween(local, duration - 33, duration - 7));
        const Scene = content[i];
        return (
          <AbsoluteFill
            key={s.start}
            style={{
              opacity,
              transform: `scale(${interpolate(local, [0, duration], [i === 4 ? 1.035 : 0.985, i === 4 ? 0.985 : 1.015], clamp)})`,
              transformOrigin: "50% 54%",
            }}
          >
            {i < 5 && (
              <AnimatedTitle
                f={local + (i === 0 ? -35 : 5)}
                eyebrow={s.eyebrow}
                title={s.title}
                sub={s.sub}
              />
            )}
            <Scene f={local} />
          </AbsoluteFill>
        );
      })}
      <SceneTransition f={f} />
      <WorkflowRail f={f} />
      <Signal f={f} />
      {f > 615 && f < 705 && (
        <div
          style={{
            position: "absolute",
            left: interpolate(f, [615, 660, 705], [1430, 960, 330], clamp),
            top: interpolate(f, [615, 660, 705], [570, 550, 548], clamp),
            width: 90,
            height: 65,
            padding: 15,
            border: "1px solid #79B38D",
            borderRadius: 12,
            background: "#282A2D",

            opacity: tween(f, 615, 628) * (1 - tween(f, 690, 705)),
            transform: `rotate(${interpolate(f, [615, 705], [-5, 5])}deg)`,
          }}
        >
          {[0, 1, 2].map((i) => (
            <div
              key={i}
              style={{
                height: 3,
                width: 46 - i * 8,
                background: C.green,
                marginBottom: 8,
              }}
            />
          ))}
        </div>
      )}
      <AbsoluteFill
        style={{
          background: "#000",
          opacity: 1 - tween(f, 0, 16) + tween(f, 1775, 1799),
          pointerEvents: "none",
        }}
      />
      {music && <Audio src={staticFile("audio/music.wav")} volume={0.6} />}
      {sfx && <Audio src={staticFile("audio/sfx.wav")} volume={0.18} />}
      {voice &&
        narration.map(({ from, durationInFrames }, i) => (
          <Sequence key={from} from={from} durationInFrames={durationInFrames}>
            <Audio src={staticFile(`audio/voice-${i + 1}.wav`)} volume={1} />
          </Sequence>
        ))}
    </AbsoluteFill>
  );
};
