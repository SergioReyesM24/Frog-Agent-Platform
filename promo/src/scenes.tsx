import React from "react";
import { C, enter, tween } from "./design";
import {
  AnimatedNode,
  Badge,
  FlowConnection,
  Mono,
  Panel,
  PanelHeader,
  RepositoryView,
  TaskCard,
} from "./components";

export const TaskScene: React.FC<{ f: number }> = ({ f }) => (
  <>
    <div
      style={{
        position: "absolute",
        left: 225,
        top: 312,
        display: "flex",
        gap: 14,
        opacity: tween(f, 38, 65),
      }}
    >
      {["Jira", "Linear", "Otros / API"].map((name, i) => (
        <div
          key={name}
          style={{
            width: 150,
            padding: "15px 0",
            textAlign: "center",
            border: `1px solid ${i === 0 ? "#656B75" : "#ffffff16"}`,
            borderRadius: 12,
            color: i === 0 ? C.green : C.gray,
            background: i === 0 ? "#FFFFFF06" : "#ffffff03",
            fontSize: 20,
            transform: `translateY(${(1 - enter(f, 35 + i * 8)) * 20}px)`,
          }}
        >
          {name}
        </div>
      ))}
    </div>
    <FlowConnection from={[705, 540]} to={[925, 540]} f={f} delay={75} />
    <FlowConnection from={[925, 540]} to={[1145, 540]} f={f} delay={104} />
    <TaskCard f={f} />
    <RepositoryView f={f} />
    <AnimatedNode x={925} y={540} label="Frog" symbol="↗" f={f} delay={75} />
    <div
      style={{
        position: "absolute",
        left: 733,
        top: 773,
        width: 390,
        textAlign: "center",
        opacity: tween(f, 150, 180),
      }}
    >
      <Mono style={{ fontSize: 16, color: C.sand }}>AGENTES AUTÓNOMOS</Mono>
      <div style={{ marginTop: 13, fontSize: 22, color: C.gray }}>
        Tu ticket activa el trabajo.
      </div>
    </div>
  </>
);

export const AgentScene: React.FC<{ f: number }> = ({ f }) => (
  <>
    <FlowConnection
      from={[315, 469]}
      to={[765, 505]}
      f={f}
      delay={45}
      bend={-70}
    />
    <FlowConnection
      from={[515, 660]}
      to={[765, 610]}
      f={f}
      delay={55}
      bend={50}
      color={C.blue}
      active={false}
    />
    <AnimatedNode
      x={315}
      y={469}
      label="Codex"
      symbol="〈〉"
      f={f}
      delay={20}
    />
    <AnimatedNode
      x={515}
      y={660}
      label="Claude Code"
      symbol="✳"
      f={f}
      delay={34}
      color={C.blue}
      selected={false}
    />
    <div
      style={{
        position: "absolute",
        left: 183,
        top: 677,
        opacity: tween(f, 65, 90),
      }}
    >
      <Badge>Agente iniciado</Badge>
    </div>
    <RepositoryView f={f} expanded />
    <div
      style={{
        position: "absolute",
        left: 795,
        top: 831,
        width: 920,
        display: "flex",
        justifyContent: "space-between",
        opacity: tween(f, 80, 100),
      }}
    >
      {["Explorar", "Analizar", "Modificar", "Preparar cambios"].map((s, i) => (
        <div
          key={s}
          style={{
            display: "flex",
            alignItems: "center",
            gap: 12,
            color: f > 90 + i * 48 ? C.green : C.gray,
            fontSize: 18,
          }}
        >
          <span
            style={{
              width: 25,
              height: 25,
              borderRadius: "50%",
              border: "1px solid currentColor",
              display: "grid",
              placeItems: "center",
              fontSize: 13,
            }}
          >
            {f > 130 + i * 48 ? "✓" : i + 1}
          </span>
          {s}
        </div>
      ))}
    </div>
  </>
);

export const ReviewScene: React.FC<{ f: number }> = ({ f }) => (
  <>
    <FlowConnection from={[600, 430]} to={[835, 545]} f={f} delay={42} />
    <FlowConnection
      from={[600, 660]}
      to={[835, 545]}
      f={f}
      delay={66}
      color={C.sand}
    />
    <FlowConnection from={[893, 545]} to={[1070, 545]} f={f} delay={92} />
    {[
      {
        repo: "equipo / web-app",
        pr: "PR #42 · Validar entradas",
        author: "Agente Frog",
      },
      {
        repo: "equipo / api",
        pr: "PR #18 · Ajustar paginación",
        author: "Equipo de desarrollo",
      },
    ].map((pr, i) => (
      <Panel
        key={pr.repo}
        x={170}
        y={340 + i * 230}
        w={430}
        h={190}
        f={f}
        delay={12 + i * 18}
      >
        <PanelHeader
          right={
            <Mono style={{ fontSize: 15, color: C.blue }}>PR abierta</Mono>
          }
        >
          {pr.repo}
        </PanelHeader>
        <div style={{ padding: "23px 25px" }}>
          <div style={{ fontSize: 23 }}>{pr.pr}</div>
          <div style={{ fontSize: 17, color: C.gray, marginTop: 18 }}>
            Origen: {pr.author}
          </div>
        </div>
      </Panel>
    ))}
    <AnimatedNode
      x={835}
      y={545}
      label="Agente revisor"
      symbol="✓"
      f={f}
      delay={54}
      color={C.blue}
    />
    <div
      style={{
        position: "absolute",
        left: 706,
        top: 720,
        opacity: tween(f, 90, 115),
      }}
    >
      <Badge>Revisión automática</Badge>
    </div>
    <Panel x={1070} y={340} w={660} h={460} f={f} delay={95}>
      <PanelHeader
      right={<Mono style={{ fontSize: 15, color: C.gray }}>PR #18</Mono>}
      >
        Revisión de pull request
      </PanelHeader>
      <div style={{ padding: "24px 29px" }}>
        <div
          style={{
            fontFamily: "JetBrains Mono",
            fontSize: 19,
            padding: "15px 18px",
            borderLeft: `2px solid ${C.red}`,
            background: "#CA93880B",
            opacity: tween(f, 115, 140),
          }}
        >
          const limit = Number(query.limit);
        </div>
        {[
          {
            label: "Posible bug",
            text: "Parámetro de paginación sin validar",
            color: C.red,
            at: 145,
          },
          {
            label: "Prueba recomendada",
            text: "Cubrir límites negativos y no numéricos",
            color: C.blue,
            at: 180,
          },
        ].map((item) => (
          <div
            key={item.label}
            style={{ marginTop: 24, opacity: tween(f, item.at, item.at + 22) }}
          >
            <div style={{ fontSize: 22, color: item.color }}>{item.label}</div>
            <div style={{ fontSize: 18, color: C.gray, marginTop: 8 }}>
              {item.text}
            </div>
          </div>
        ))}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            marginTop: 31,
            opacity: tween(f, 240, 265),
          }}
        >
          <Badge>Revisión publicada</Badge>
          <span style={{ fontSize: 18, color: C.blue }}>
            Comentarios en la PR ↗
          </span>
        </div>
      </div>
    </Panel>
    <div
      style={{
        position: "absolute",
        left: 190,
        top: 839,
        fontSize: 17,
        color: C.gray,
        opacity: tween(f, 95, 120),
      }}
    >
      Repositorios configurados · GitHub / Bitbucket
    </div>
  </>
);

export const EvaluationScene: React.FC<{ f: number }> = ({ f }) => {
  const valid = f >= 164,
    saved = f >= 234;
  const cursorX = tween(f, 205, 232, 590, 280);
  const cursorY = tween(f, 205, 232, 584, 700);
  return (
    <>
      <FlowConnection from={[1040, 560]} to={[1170, 560]} f={f} delay={65} />
      <Panel x={180} y={330} w={860} h={515} f={f} delay={8}>
        <PanelHeader right={<Badge color={C.blue}>Agente evaluador</Badge>}>
          Aplicación · entorno configurado
        </PanelHeader>
        <div style={{ padding: "29px 37px", position: "relative" }}>
          <div style={{ fontSize: 18, color: C.gray }}>EQUIPO / CONTACTO</div>
          <div style={{ fontSize: 30, marginTop: 16, fontWeight: 500 }}>
            Actualiza tu correo
          </div>
          <div style={{ fontSize: 18, color: C.gray, marginTop: 27 }}>
            Correo electrónico
          </div>
          <div
            style={{
              marginTop: 11,
              border: `1px solid ${valid ? "#656B75" : f > 90 ? C.red : "#656B75"}`,
              padding: "16px 19px",
              borderRadius: 5,
              fontSize: 23,
              color: C.white,
              background: "#FFFFFF04",
            }}
          >
            {f < 84 ? "Introduce tu correo" : valid ? "ana@empresa.es" : "ana@"}
          </div>
          <div
            style={{
              fontSize: 17,
              color: valid ? C.gray : C.red,
              marginTop: 12,
              height: 24,
              opacity: tween(f, 95, 110),
            }}
          >
            {valid ? "Formato válido" : "Introduce un correo válido"}
          </div>
          <div
            style={{
              display: "inline-block",
              background: valid ? C.green : "#52565B",
              color: valid ? C.bg : C.white,
              borderRadius: 5,
              padding: "12px 31px",
              fontSize: 21,
              marginTop: 22,
            }}
          >
            {saved ? "Guardado" : "Guardar"}
          </div>
          <span
            style={{
              marginLeft: 25,
              fontSize: 18,
              color: C.green,
              opacity: tween(f, 240, 260),
            }}
          >
            ✓ Correo guardado
          </span>
        </div>
      </Panel>
      <svg
        width={1920}
        height={1080}
        style={{
          position: "absolute",
          inset: 0,
          pointerEvents: "none",
          opacity: tween(f, 55, 78) * (1 - tween(f, 265, 280)),
        }}
      >
        <path
          d="M0 0 L0 24 L7 18 L12 29 L18 26 L13 16 L24 16 Z"
          fill={C.white}
          stroke={C.bg}
          strokeWidth={2}
          transform={`translate(${cursorX} ${cursorY})`}
        />
      </svg>
      <Panel x={1170} y={350} w={560} h={455} f={f} delay={44}>
        <PanelHeader>Criterios del ticket · FRG-128</PanelHeader>
        <div style={{ padding: "23px 29px" }}>
          {[
            { text: "Rechaza un correo inválido", at: 112 },
            { text: "Acepta un correo válido", at: 179 },
            { text: "Guarda el formulario", at: 254 },
          ].map((item) => (
            <div
              key={item.text}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 15,
                margin: "26px 0",
                fontSize: 21,
                color: f > item.at ? C.white : C.gray,
              }}
            >
              <span
                style={{ fontSize: 24, color: f > item.at ? C.green : C.gray }}
              >
                {f > item.at ? "✓" : "○"}
              </span>
              {item.text}
            </div>
          ))}
          <div
            style={{
              borderTop: "1px solid #FFFFFF15",
              paddingTop: 24,
              marginTop: 24,
              opacity: tween(f, 270, 295),
            }}
          >
            <Badge>Evaluación completada</Badge>
            <div style={{ fontSize: 18, color: C.blue, marginTop: 20 }}>
              Informe y evidencias por criterio ↗
            </div>
          </div>
        </div>
      </Panel>
      <div
        style={{
          position: "absolute",
          left: 215,
          top: 872,
          fontSize: 18,
          color: C.gray,
          opacity: tween(f, 100, 130),
        }}
      >
        Cambio → aplicación → comportamiento observado
      </div>
    </>
  );
};

export const RepositoryAnalysisScene: React.FC<{ f: number }> = ({ f }) => (
  <>
    <Panel x={180} y={312} w={1550} h={560} f={f} delay={5}>
      <PanelHeader
        right={
          <Mono style={{ fontSize: 16, color: C.sand }}>
            Frog / Repositorios
          </Mono>
        }
      >
        Analizar un repositorio
      </PanelHeader>
      <div style={{ display: "flex", height: 494 }}>
        <div
          style={{
            width: 580,
            padding: "25px 32px",
            borderRight: "1px solid #FFFFFF14",
          }}
        >
          <div style={{ fontSize: 17, color: C.gray }}>Repositorio</div>
          <div
            style={{
              padding: "14px 18px",
              border: "1px solid #656B75",
              borderRadius: 5,
              marginTop: 10,
              fontSize: 22,
              display: "flex",
              justifyContent: "space-between",
            }}
          >
            <span>equipo / web-app</span>
            <span style={{ color: C.gray }}>⌄</span>
          </div>
          <div style={{ fontSize: 17, color: C.gray, marginTop: 24 }}>
            ¿Qué quieres analizar?
          </div>
          {["Posibles bugs", "Código sin uso"].map((label, i) => (
            <div
              key={label}
              style={{
                display: "flex",
                gap: 15,
                alignItems: "center",
                fontSize: 22,
                padding: "14px 16px",
                marginTop: 12,
                border: "1px solid #43464A",
                borderRadius: 5,
                color: i === 0 ? C.red : C.sand,
              }}
            >
              <span style={{ fontSize: 17 }}>✓</span>
              {label}
            </div>
          ))}
          <div
            style={{
              display: "inline-block",
              marginTop: 23,
              padding: "13px 24px",
              borderRadius: 5,
              background: f < 100 ? C.green : "#FFFFFF0C",
              color: f < 100 ? C.bg : C.gray,
              fontSize: 21,
            }}
          >
            {f < 100
              ? "Analizar repositorio"
              : f < 190
                ? "Analizando…"
                : "Análisis completado"}
          </div>
          <div style={{ fontSize: 16, color: C.gray, marginTop: 16 }}>
            Sin ticket ni pull request previa.
          </div>
        </div>
        <div style={{ flex: 1, padding: "29px 33px" }}>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
            }}
          >
            <span style={{ fontSize: 27 }}>Informe del repositorio</span>
            <span style={{ fontSize: 16, color: C.gray }}>rama principal</span>
          </div>
          {[
            {
              title: "Posible bug",
              detail: "Entradas sin validar en el formulario",
              color: C.red,
              at: 112,
            },
            {
              title: "Código sin uso",
              detail: "Función auxiliar sin referencias",
              color: C.sand,
              at: 155,
            },
          ].map((item) => (
            <div
              key={item.title}
              style={{
                marginTop: 24,
                padding: "19px 22px",
                border: "1px solid #43464A",
                borderRadius: 6,
                opacity: tween(f, item.at, item.at + 22),
              }}
            >
              <div style={{ fontSize: 23, color: item.color }}>
                {item.title}
              </div>
              <div style={{ fontSize: 19, color: C.gray, marginTop: 10 }}>
                {item.detail}
              </div>
            </div>
          ))}
          <div
            style={{
              display: "flex",
              gap: 29,
              marginTop: 29,
              fontSize: 18,
              color: C.blue,
              opacity: tween(f, 204, 224),
            }}
          >
            <span>Ver evidencias ↗</span>
            <span>Descargar informe ↓</span>
            <span>Consultar logs ↗</span>
          </div>
        </div>
      </div>
    </Panel>
  </>
);

export const BrandScene: React.FC<{ f: number }> = ({ f }) => {
  const converge = tween(f, 0, 53);
  const title = tween(f, 23, 49);
  return (
    <>
      <svg
        width={1920}
        height={1080}
        style={{
          position: "absolute",
          inset: 0,
          opacity: 1 - tween(f, 55, 88),
        }}
      >
        {Array.from({ length: 22 }, (_, i) => {
          const angle = i * 2.399;
          const radius = 280 + (i % 4) * 115;
          const x = 960 + Math.cos(angle) * radius * (1 - converge);
          const y = 535 + Math.sin(angle) * radius * 0.58 * (1 - converge);
          return (
            <g key={i}>
              <line
                x1={x}
                y1={y}
                x2={960}
                y2={535}
                stroke={C.blue}
                strokeOpacity={0.14}
              />
              <circle
                cx={x}
                cy={y}
                r={3 + (i % 3)}
                fill={i % 3 === 0 ? C.green : i % 3 === 1 ? C.blue : C.sand}
              />
            </g>
          );
        })}
      </svg>
      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          top: 435,
          textAlign: "center",
          opacity: title,
          transform: `scale(${0.96 + 0.04 * title})`,
        }}
      >
        <div
          style={{
            fontFamily: "Lora, serif",
            fontSize: 78,
            fontWeight: 400,
            letterSpacing: -2,
          }}
        >
          <span style={{ color: C.green }}>Frog</span> Agent Platform
        </div>
        <div
          style={{
            fontSize: 30,
            color: "#C1BDB5",
            marginTop: 34,
            letterSpacing: -0.7,
            opacity: tween(f, 37, 60),
          }}
        >
          Automatiza parte de tu flujo de desarrollo.
        </div>
        <div
          style={{
            width: 70,
            height: 2,
            background: C.green,
            margin: "42px auto",

            transform: `scaleX(${tween(f, 45, 70)})`,
          }}
        />
      </div>
    </>
  );
};
