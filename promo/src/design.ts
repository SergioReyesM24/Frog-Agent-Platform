import { Easing, interpolate, spring } from "remotion";

export const C = {
  bg: "#101112",
  surface: "#202225",
  green: "#79B38D",
  white: "#EEEAE2",
  gray: "#A7A7A3",
  blue: "#91A5BD",
  sand: "#C5B590",
  red: "#CA9388",
  amber: "#C4AE7C",
};
export const clamp = {
  extrapolateLeft: "clamp",
  extrapolateRight: "clamp",
} as const;
export const ease = Easing.bezier(0.22, 1, 0.36, 1);
export const tween = (f: number, start: number, end: number, a = 0, b = 1) =>
  interpolate(f, [start, end], [a, b], { ...clamp, easing: ease });
export const enter = (f: number, delay = 0) =>
  spring({
    fps: 30,
    frame: f - delay,
    config: { damping: 22, stiffness: 95, mass: 1.1 },
  });
export const scenes = [
  {
    start: 0,
    end: 300,
    label: "Tarea",
    eyebrow: "01 / ACTIVAR",
    title: "Agentes autónomos, desde tus tickets.",
    sub: "Jira, Linear y otros sistemas conectados por API.",
  },
  {
    start: 300,
    end: 660,
    label: "Agente",
    eyebrow: "02 / DELEGAR",
    title: "Cada ticket pone un agente a trabajar.",
    sub: "Implementación autónoma sobre tus repositorios.",
  },
  {
    start: 660,
    end: 1020,
    label: "Revisión",
    eyebrow: "03 / REVISAR",
    title: "Revisión automática de pull requests.",
    sub: "En los repositorios que configures. También para las PR de tu equipo.",
  },
  {
    start: 1020,
    end: 1380,
    label: "Evaluación",
    eyebrow: "04 / EVALUAR",
    title: "Evalúa los cambios en la aplicación.",
    sub: "Un agente navega y comprueba los criterios del ticket.",
  },
  {
    start: 1380,
    end: 1680,
    label: "Análisis",
    eyebrow: "05 / ANALIZAR",
    title: "Analiza tus repositorios cuando quieras.",
    sub: "Posibles bugs y código sin uso, desde una interfaz sencilla.",
  },
  { start: 1680, end: 1800, label: "Frog", eyebrow: "", title: "", sub: "" },
] as const;
