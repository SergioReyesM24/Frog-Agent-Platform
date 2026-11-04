import React from "react";
import { interpolate } from "remotion";
import { C, clamp, enter, tween } from "./design";

export const Mono: React.FC<
  React.PropsWithChildren<{ style?: React.CSSProperties }>
> = ({ children, style }) => (
  <span style={{ fontFamily: "JetBrains Mono", fontSize: 18, ...style }}>
    {children}
  </span>
);
export const Badge: React.FC<React.PropsWithChildren<{ color?: string }>> = ({
  children,
  color = C.green,
}) => (
  <span
    style={{
      display: "inline-flex",
      alignItems: "center",
      gap: 10,
      color,
      fontSize: 17,
      fontWeight: 500,
      border: `1px solid ${color}40`,
      borderRadius: 5,
      padding: "9px 16px",
      background: `${color}0C`,
      whiteSpace: "nowrap",
    }}
  >
    <span
      style={{ width: 6, height: 6, borderRadius: "50%", background: color }}
    />
    {children}
  </span>
);
export const Panel: React.FC<
  React.PropsWithChildren<{
    x: number;
    y: number;
    w: number;
    h?: number;
    f: number;
    delay?: number;
    style?: React.CSSProperties;
  }>
> = ({ x, y, w, h, f, delay = 0, style, children }) => {
  const p = enter(f, delay);
  return (
    <div
      style={{
        position: "absolute",
        left: x,
        top: y,
        width: w,
        height: h,
        opacity: Math.min(1, p),
        transform: `translateY(${(1 - p) * 20}px)`,
        border: "1px solid #43464A",
        borderRadius: 8,
        background: C.surface,
        boxShadow: "0 8px 20px #0002",
        overflow: "hidden",
        ...style,
      }}
    >
      {children}
    </div>
  );
};
export const PanelHeader: React.FC<
  React.PropsWithChildren<{ right?: React.ReactNode }>
> = ({ children, right }) => (
  <div
    style={{
      height: 66,
      padding: "0 26px",
      display: "flex",
      alignItems: "center",
      justifyContent: "space-between",
      borderBottom: "1px solid #ffffff0D",
      color: C.gray,
      fontSize: 18,
    }}
  >
    <span>{children}</span>
    {right ?? (
      <span style={{ display: "flex", gap: 7 }}>
        {[0, 1, 2].map((i) => (
          <i
            key={i}
            style={{
              width: 6,
              height: 6,
              background: "#73777E",
              borderRadius: "50%",
            }}
          />
        ))}
      </span>
    )}
  </div>
);

export const FlowConnection: React.FC<{
  from: [number, number];
  to: [number, number];
  f: number;
  delay?: number;
  color?: string;
  bend?: number;
  active?: boolean;
}> = ({ from, to, f, delay = 0, color = C.blue, bend = 0, active = true }) => {
  const p = tween(f, delay, delay + 42);
  const phase = (Math.max(0, f - delay) / 100) % 1;
  const dx = to[0] - from[0];
  const d = `M ${from.join(" ")} C ${from[0] + dx * 0.45} ${from[1] + bend}, ${to[0] - dx * 0.45} ${to[1] + bend}, ${to.join(" ")}`;
  return (
    <svg
      width="1920"
      height="1080"
      style={{
        position: "absolute",
        inset: 0,
        overflow: "visible",
        pointerEvents: "none",
      }}
    >
      <path
        d={d}
        fill="none"
        stroke={color}
        strokeOpacity={0.13}
        strokeWidth={2}
      />
      <path
        d={d}
        pathLength={1}
        fill="none"
        stroke={color}
        strokeOpacity={0.65}
        strokeWidth={2}
        strokeDasharray={1}
        strokeDashoffset={1 - p}
      />
      {active && p > 0.5 && (
        <>
          <path
            d={d}
            pathLength={1}
            fill="none"
            stroke={C.sand}
            strokeWidth={4}
            strokeLinecap="round"
            strokeDasharray=".001 .999"
            strokeDashoffset={-phase}
          />
        </>
      )}
    </svg>
  );
};
export const AnimatedNode: React.FC<{
  x: number;
  y: number;
  label: string;
  symbol: string;
  f: number;
  delay?: number;
  color?: string;
  selected?: boolean;
}> = ({
  x,
  y,
  label,
  symbol,
  f,
  delay = 0,
  color = C.sand,
  selected = true,
}) => {
  const p = enter(f, delay);
  return (
    <div
      style={{
        position: "absolute",
        left: x - 58,
        top: y - 58,
        width: 116,
        textAlign: "center",
        opacity: p,
        transform: `scale(${p})`,
      }}
    >
      <div
        style={{
          height: 116,
          borderRadius: 22,
          border: `1px solid ${color}${selected ? "9A" : "40"}`,
          background: C.surface,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: 36,
          color: selected ? color : C.gray,
          fontFamily: "JetBrains Mono",
        }}
      >
        {symbol}
      </div>
      <div
        style={{
          marginTop: 29,
          fontSize: 21,
          color: selected ? C.white : C.gray,
          whiteSpace: "nowrap",
          position: "absolute",
          width: 220,
          left: -52,
        }}
      >
        {label}
      </div>
    </div>
  );
};

export const TaskCard: React.FC<{
  f: number;
  x?: number;
  y?: number;
  compact?: boolean;
}> = ({ f, x = 225, y = 398, compact = false }) => (
  <Panel
    x={x}
    y={y}
    w={compact ? 310 : 480}
    h={compact ? 150 : 286}
    f={f}
    delay={35}
  >
    <div style={{ padding: compact ? "22px" : "28px 30px" }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
        }}
      >
        <Mono style={{ color: C.gray }}>FRG-128</Mono>
        <Badge>Preparada</Badge>
      </div>
      <div
        style={{
          fontSize: compact ? 23 : 31,
          fontWeight: 600,
          lineHeight: 1.3,
          marginTop: 25,
        }}
      >
        Validar entradas
        <br />
        del formulario
      </div>
      {!compact && (
        <>
          <div style={{ fontSize: 19, color: C.gray, marginTop: 18 }}>
            Añade validación y pruebas unitarias.
          </div>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 12,
              marginTop: 28,
              fontSize: 17,
            }}
          >
            <span
              style={{
                width: 24,
                height: 24,
                borderRadius: 8,
                background: C.surface,
                color: C.green,
                textAlign: "center",
              }}
            >
              ↗
            </span>{" "}
            equipo / web-app{" "}
            <span style={{ marginLeft: "auto", color: C.gray }}>
              Desarrollo
            </span>
          </div>
        </>
      )}
    </div>
  </Panel>
);

const originalCode = [
  "export function isValidEmail(value: string) {",
  '  return value.includes("@");',
  "}",
];
const modifiedCode = [
  "export function isValidEmail(value: string) {",
  "  const email = value.trim();",
  "  return /^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$/.test(email);",
  "}",
];
export const CodeDiff: React.FC<{ f: number; editAt?: number }> = ({
  f,
  editAt = 140,
}) => {
  const edited = f >= editAt;
  const lines = edited ? modifiedCode : originalCode;
  return (
    <div
      style={{
        padding: "28px 0",
        fontFamily: "JetBrains Mono",
        fontSize: 22,
        lineHeight: 2.1,
      }}
    >
      {lines.map((line, i) => (
        <div
          key={i}
          style={{
            display: "flex",
            background: edited && i > 0 && i < 3 ? "#79B38D0D" : "transparent",
            borderLeft:
              edited && i > 0 && i < 3
                ? `3px solid ${C.green}`
                : "3px solid transparent",
            minHeight: 47,
            opacity: tween(f, 40 + i * 14, 60 + i * 14),
          }}
        >
          <span
            style={{
              color: "#858993",
              width: 66,
              textAlign: "center",
              flexShrink: 0,
              fontSize: 18,
            }}
          >
            {i + 1}
          </span>
          <span
            style={{
              color: i === 0 ? C.blue : edited && i < 3 ? C.green : "#D4D2CD",
              whiteSpace: "pre",
              fontSize: i === 2 ? 19 : 22,
            }}
          >
            {edited && i > 0 && i < 3
              ? line.slice(
                  0,
                  Math.ceil(
                    line.length *
                      tween(
                        f,
                        editAt + (i - 1) * 18,
                        editAt + 26 + (i - 1) * 18,
                      ),
                  ),
                )
              : line}
          </span>
        </div>
      ))}
      <div style={{ padding: "26px 34px", fontSize: 18, color: C.gray }}>
        {edited ? (
          <span style={{ color: C.green }}>
            + 2 líneas · validación y normalización
          </span>
        ) : (
          "Explorando el contexto del repositorio…"
        )}
      </div>
    </div>
  );
};

export const RepositoryView: React.FC<{ f: number; expanded?: boolean }> = ({
  f,
  expanded = false,
}) => (
  <Panel
    x={expanded ? 765 : 1145}
    y={expanded ? 315 : 382}
    w={expanded ? 1000 : 540}
    h={expanded ? 480 : 330}
    f={f}
    delay={expanded ? 30 : 75}
  >
    <PanelHeader
      right={
        <Mono style={{ fontSize: 16, color: C.blue }}>rama de trabajo</Mono>
      }
    >
      ⌘ &nbsp; equipo / web-app
    </PanelHeader>
    {expanded ? (
      <div style={{ display: "flex", height: 410 }}>
        <div
          style={{
            width: 222,
            borderRight: "1px solid #ffffff0D",
            padding: "28px 22px",
            fontSize: 19,
            lineHeight: 2.4,
            color: C.gray,
          }}
        >
          <div>⌄ src</div>
          <div style={{ color: C.white, paddingLeft: 15 }}>⌄ validation</div>
          <div
            style={{
              background: "#91A5BD16",
              color: C.green,
              fontSize: 17,
              borderRadius: 8,
              padding: "0 8px",
            }}
          >
            email.ts
          </div>
          <div style={{ paddingLeft: 15 }}>form.tsx</div>
          <div>⌄ tests</div>
          <div style={{ paddingLeft: 15, fontSize: 17 }}>email.test.ts</div>
        </div>
        <div style={{ flex: 1 }}>
          <div
            style={{
              height: 48,
              borderBottom: "1px solid #ffffff0D",
              padding: "14px 30px",
              fontSize: 16,
              color: C.gray,
            }}
          >
            src / validation / <span style={{ color: C.white }}>email.ts</span>
          </div>
          <CodeDiff f={f} />
        </div>
      </div>
    ) : (
      <div
        style={{
          padding: "26px 34px",
          fontFamily: "JetBrains Mono",
          fontSize: 23,
          lineHeight: 1.8,
          color: C.gray,
        }}
      >
        <div>
          ⌄ <span style={{ color: C.white }}>web-app</span>
        </div>
        <div>&nbsp; ├─ src/</div>
        <div style={{ color: C.green }}>&nbsp; ├─ tests/</div>
        <div>&nbsp; └─ package.json</div>
      </div>
    )}
  </Panel>
);

export const AnimatedTitle: React.FC<{
  f: number;
  eyebrow: string;
  title: string;
  sub: string;
}> = ({ f, eyebrow, title, sub }) => (
  <div
    style={{
      position: "absolute",
      left: 96,
      top: 99,
      opacity: tween(f, 12, 34),
      transform: `translateY(${interpolate(enter(f, 10), [0, 1], [16, 0], clamp)}px)`,
    }}
  >
    <Mono style={{ fontSize: 16, color: C.sand, letterSpacing: 1.5 }}>
      {eyebrow}
    </Mono>
    <div
      style={{
        fontFamily: "Lora, serif",
        fontSize: 56,
        fontWeight: 400,
        letterSpacing: -1.2,
        lineHeight: 1.2,
        marginTop: 22,
      }}
    >
      {title}
    </div>
    <div style={{ fontSize: 24, color: C.gray, marginTop: 19 }}>{sub}</div>
  </div>
);
