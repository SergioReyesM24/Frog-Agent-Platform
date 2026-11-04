import { interpolate } from "remotion";
import { C, clamp, scenes, tween } from "./design";

// Stable visual objects survive each edit: panel → network node → next panel.
// Coordinates describe the actual panels, keeping the morph attached to the UI.
const layouts = [
  [
    [225, 398, 480, 286],
    [867, 482, 116, 116],
    [1145, 382, 540, 330],
  ],
  [
    [257, 411, 116, 116],
    [457, 602, 116, 116],
    [765, 315, 1000, 480],
  ],
  [
    [170, 340, 430, 190],
    [777, 487, 116, 116],
    [1070, 340, 660, 460],
  ],
  [
    [180, 330, 860, 515],
    [1170, 350, 560, 455],
    [1170, 350, 560, 455],
  ],
  [
    [180, 312, 580, 560],
    [790, 460, 870, 100],
    [790, 588, 870, 100],
  ],
  [
    [952, 527, 16, 16],
    [952, 527, 16, 16],
    [952, 527, 16, 16],
  ],
];
export const SceneTransition = ({ f }: { f: number }) => {
  const index = scenes.findIndex((s, i) => i < 5 && Math.abs(f - s.end) < 38);
  if (index < 0) return null;
  const local = f - scenes[index].end;
  const alpha = interpolate(local, [-38, -25, 23, 38], [0, 0.9, 0.9, 0], clamp);
  const nodes = layouts[index].map((rect, i) => {
    const target = layouts[index + 1][i];
    const midX = 640 + i * 320,
      midY = 535 + Math.sin(i * 1.8) * 90;
    const cx = interpolate(
      local,
      [-38, 0, 38],
      [rect[0] + rect[2] / 2, midX, target[0] + target[2] / 2],
      clamp,
    );
    const cy = interpolate(
      local,
      [-38, 0, 38],
      [rect[1] + rect[3] / 2, midY, target[1] + target[3] / 2],
      clamp,
    );
    const w = interpolate(
      local,
      [-38, -5, 5, 38],
      [rect[2], 28, 28, target[2]],
      clamp,
    );
    const h = interpolate(
      local,
      [-38, -5, 5, 38],
      [rect[3], 28, 28, target[3]],
      clamp,
    );
    return { cx, cy, w, h };
  });
  return (
    <svg
      width={1920}
      height={1080}
      style={{
        position: "absolute",
        inset: 0,
        opacity: alpha,
        pointerEvents: "none",
      }}
    >
      {nodes.slice(0, 2).map((n, i) => {
        const next = nodes[i + 1];
        return (
          <path
            key={i}
            d={`M ${n.cx} ${n.cy} C ${n.cx + 180} ${n.cy - 120} ${next.cx - 180} ${next.cy + 120} ${next.cx} ${next.cy}`}
            fill="none"
            stroke={C.blue}
            strokeWidth={1.5}
            opacity={tween(local, -38, -14) * (1 - tween(local, 14, 38))}
          />
        );
      })}
      {nodes.map((n, i) => (
        <g key={i}>
          <rect
            x={n.cx - n.w / 2}
            y={n.cy - n.h / 2}
            width={n.w}
            height={n.h}
            rx={Math.min(22, n.w / 2)}
            fill={C.surface}
            stroke="#656B75"
          />
          <circle
            cx={n.cx}
            cy={n.cy}
            r={3}
            fill={i === 0 ? C.green : i === 1 ? C.blue : C.sand}
            opacity={1 - tween(Math.abs(local), 8, 32)}
          />
        </g>
      ))}
    </svg>
  );
};
