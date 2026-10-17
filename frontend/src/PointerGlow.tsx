import { useEffect } from "react";

type Point = { x: number; y: number };
type Dot = Point & {
  startedAt: number;
  lastSeenAt: number;
  proximity: number;
  lastSeenStage: number;
  blinkOffset: number;
};

const gridSize = 24;
const gridOffset = gridSize / 2;
const pixelSize = 8;
const openingStages: [number, number][] = [
  [pixelSize, 1], [pixelSize, 2], [pixelSize, 3], [pixelSize, 4], [pixelSize, 6], [pixelSize, pixelSize],
];
const stageDuration = 70;
const glowRadius = 88;
const trailHold = 80;
const dotLifetime = trailHold + openingStages.length * stageDuration;

function pointerGlowEnabled() {
  return window.matchMedia("(hover: hover) and (pointer: fine)").matches
    && !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function blinkOffsetFor(column: number, row: number) {
  let hash = Math.imul(column, 73856093) ^ Math.imul(row, 19349663);
  hash = Math.imul(hash ^ (hash >>> 13), 1274126177);
  return (hash >>> 0) % 60;
}

function PointerGlow() {
  useEffect(() => {
    if (!pointerGlowEnabled() || !document.getElementById("platform-content")) return;

    const canvas = document.createElement("canvas");
    canvas.className = "platform-pointer-glow";
    canvas.setAttribute("aria-hidden", "true");
    document.body.append(canvas);
    const context = canvas.getContext("2d");
    if (!context) {
      canvas.remove();
      return;
    }

    const dots = new Map<string, Dot>();
    const accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#a4df7d";
    let frame: number | undefined;
    let hasPointer = false;
    let glowX = 0;
    let glowY = 0;
    let clientX = 0;
    let clientY = 0;
    let lastDrawPointer: Point | null = null;

    function requestDraw() {
      if (frame === undefined) frame = window.requestAnimationFrame(draw);
    }

    function resize() {
      const bounds = canvas.getBoundingClientRect();
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.ceil(bounds.width * ratio);
      canvas.height = Math.ceil(bounds.height * ratio);
      context!.setTransform(ratio, 0, 0, ratio, 0, 0);
      context!.imageSmoothingEnabled = false;
      dots.clear();
      lastDrawPointer = null;
      if (hasPointer) {
        glowX = clientX - bounds.left;
        glowY = clientY - bounds.top;
      }
      requestDraw();
    }

    function illuminateNearbyDots(time: number, centerX: number, centerY: number) {
      const firstColumn = Math.floor((centerX - glowRadius - gridOffset) / gridSize);
      const lastColumn = Math.ceil((centerX + glowRadius - gridOffset) / gridSize);
      const firstRow = Math.floor((centerY - glowRadius - gridOffset) / gridSize);
      const lastRow = Math.ceil((centerY + glowRadius - gridOffset) / gridSize);

      for (let row = firstRow; row <= lastRow; row += 1) {
        for (let column = firstColumn; column <= lastColumn; column += 1) {
          const dotX = gridOffset + column * gridSize;
          const dotY = gridOffset + row * gridSize;
          const distance = Math.hypot(dotX - centerX, dotY - centerY);
          if (distance > glowRadius) continue;

          const key = `${column}:${row}`;
          const proximity = Math.max(0.45, 1 - (distance / glowRadius) * 0.55);
          const dot = dots.get(key);
          if (!dot) {
            dots.set(key, {
              x: dotX, y: dotY, startedAt: time, lastSeenAt: time, proximity,
              lastSeenStage: 0, blinkOffset: blinkOffsetFor(column, row),
            });
          } else {
            if (time - dot.lastSeenAt > trailHold) dot.startedAt = time;
            dot.lastSeenAt = time;
            dot.proximity = proximity;
          }
          const activeDot = dots.get(key)!;
          activeDot.lastSeenStage = Math.min(openingStages.length - 1, Math.floor((time - activeDot.startedAt) / stageDuration));
        }
      }
    }

    function drawDot(dot: Dot, time: number) {
      const age = time - dot.startedAt;
      if (age < 0) return;
      const flicker = age < 70 ? 0.55 + age / 160
        : age < 70 + dot.blinkOffset ? 0.95
          : age < 180 + dot.blinkOffset ? 0.48
            : age < 300 + dot.blinkOffset ? 0.95
              : age < 440 + dot.blinkOffset ? 0.48 : 1;
      const missing = time - dot.lastSeenAt;
      const tailAge = missing - trailHold;
      const closingDuration = (dot.lastSeenStage + 1) * stageDuration;
      if (tailAge >= closingDuration) return;
      const openingStage = Math.min(openingStages.length - 1, Math.floor(age / stageDuration));
      const closingStages = tailAge > 0 ? Math.floor(tailAge / stageDuration) : -1;
      const stage = closingStages < 0
        ? (missing === 0 ? openingStage : dot.lastSeenStage)
        : Math.max(0, dot.lastSeenStage - closingStages);
      const [width, height] = openingStages[stage];
      const fade = tailAge <= 0 ? 1 : 1 - tailAge / closingDuration;
      const alpha = flicker * dot.proximity * fade * 0.78;
      if (alpha <= 0) return;
      context!.globalAlpha = alpha;
      context!.fillStyle = accent;
      context!.fillRect(dot.x - width / 2, dot.y - height / 2, width, height);
    }

    function draw(time: number) {
      frame = undefined;
      if (hasPointer) {
        const currentPointer = { x: glowX, y: glowY };
        const distance = lastDrawPointer ? Math.hypot(currentPointer.x - lastDrawPointer.x, currentPointer.y - lastDrawPointer.y) : 0;
        const steps = Math.ceil(distance / (gridSize / 2));
        if (steps === 0) illuminateNearbyDots(time, currentPointer.x, currentPointer.y);
        else for (let step = 1; step <= steps; step += 1) {
          const progress = step / steps;
          illuminateNearbyDots(time, lastDrawPointer!.x + (currentPointer.x - lastDrawPointer!.x) * progress, lastDrawPointer!.y + (currentPointer.y - lastDrawPointer!.y) * progress);
        }
        lastDrawPointer = currentPointer;
      } else lastDrawPointer = null;

      const ratio = window.devicePixelRatio || 1;
      context!.clearRect(0, 0, canvas.width / ratio, canvas.height / ratio);
      for (const [key, dot] of dots) {
        drawDot(dot, time);
        if (time - dot.lastSeenAt > dotLifetime) dots.delete(key);
      }
      context!.globalAlpha = 1;
      if (hasPointer || dots.size) requestDraw();
    }

    function followPointer(event: PointerEvent) {
      const bounds = canvas.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) {
        hasPointer = false;
        lastDrawPointer = null;
        requestDraw();
        return;
      }
      clientX = event.clientX;
      clientY = event.clientY;
      glowX = clientX - bounds.left;
      glowY = clientY - bounds.top;
      hasPointer = true;
      requestDraw();
    }

    function leaveWindow() {
      hasPointer = false;
      lastDrawPointer = null;
      requestDraw();
    }

    window.addEventListener("resize", resize);
    window.addEventListener("pointerleave", leaveWindow);
    document.addEventListener("pointermove", followPointer);
    resize();
    return () => {
      window.removeEventListener("resize", resize);
      window.removeEventListener("pointerleave", leaveWindow);
      document.removeEventListener("pointermove", followPointer);
      if (frame !== undefined) window.cancelAnimationFrame(frame);
      canvas.remove();
    };
  }, []);

  return null;
}

export { PointerGlow };
