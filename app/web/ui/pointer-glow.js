(() => {
  const gridSize = 24;
  const gridOffset = gridSize / 2;
  const pixelSize = 8;
  const openingStages = [[pixelSize, 1], [pixelSize, 2], [pixelSize, 3], [pixelSize, 4], [pixelSize, 6], [pixelSize, pixelSize]];
  const stageDuration = 70;
  const glowRadius = 88;
  const trailHold = 80;
  const maxCloseDuration = openingStages.length * stageDuration;
  const dotLifetime = trailHold + maxCloseDuration;
  const dimmedFlicker = 0.48;

  function initialize() {
    if (!document.getElementById("platform-content")) return;
    if (!window.matchMedia("(hover: hover) and (pointer: fine)").matches) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

    const canvas = document.createElement("canvas");
    canvas.className = "platform-pointer-glow";
    canvas.setAttribute("aria-hidden", "true");
    document.body.append(canvas);

    const context = canvas.getContext("2d");
    if (!context) {
      canvas.remove();
      return;
    }

    const dots = new Map();
    const accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#a4df7d";
    let frame = 0;
    let hasPointer = false;
    let glowX = 0;
    let glowY = 0;
    let clientX = 0;
    let clientY = 0;
    let lastDrawPointer = null;

    function resize() {
      const bounds = canvas.getBoundingClientRect();
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.ceil(bounds.width * ratio);
      canvas.height = Math.ceil(bounds.height * ratio);
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      context.imageSmoothingEnabled = false;
      dots.clear();
      lastDrawPointer = null;
      if (hasPointer) {
        glowX = clientX - bounds.left;
        glowY = clientY - bounds.top;
      }
      requestDraw();
    }

    function requestDraw() {
      if (!frame) frame = window.requestAnimationFrame(draw);
    }

    function blinkOffsetFor(column, row) {
      let hash = Math.imul(column, 73856093) ^ Math.imul(row, 19349663);
      hash = Math.imul(hash ^ (hash >>> 13), 1274126177);
      return (hash >>> 0) % 60;
    }

    function illuminateNearbyDots(time, centerX, centerY) {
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
          let dot = dots.get(key);
          if (!dot) {
            dot = {
              x: dotX,
              y: dotY,
              startedAt: time,
              lastSeenAt: time,
              proximity,
              lastSeenStage: 0,
              blinkOffset: blinkOffsetFor(column, row),
            };
            dots.set(key, dot);
          } else {
            if (time - dot.lastSeenAt > trailHold) dot.startedAt = time;
            dot.lastSeenAt = time;
            dot.proximity = proximity;
          }
          dot.lastSeenStage = Math.min(
            openingStages.length - 1,
            Math.floor((time - dot.startedAt) / stageDuration),
          );
        }
      }
    }

    function drawDot(dot, time) {
      const age = time - dot.startedAt;
      if (age < 0) return;

      let flicker = 1;
      if (age < 70) flicker = 0.55 + age / 160;
      else if (age < 70 + dot.blinkOffset) flicker = 0.95;
      else if (age < 180 + dot.blinkOffset) flicker = dimmedFlicker;
      else if (age < 300 + dot.blinkOffset) flicker = 0.95;
      else if (age < 440 + dot.blinkOffset) flicker = dimmedFlicker;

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

      context.globalAlpha = alpha;
      context.fillStyle = accent;
      context.fillRect(dot.x - width / 2, dot.y - height / 2, width, height);
    }

    function draw(time) {
      frame = 0;

      if (hasPointer) {
        const currentPointer = { x: glowX, y: glowY };
        const distance = lastDrawPointer
          ? Math.hypot(currentPointer.x - lastDrawPointer.x, currentPointer.y - lastDrawPointer.y)
          : 0;
        const steps = Math.ceil(distance / (gridSize / 2));

        if (steps === 0) {
          illuminateNearbyDots(time, currentPointer.x, currentPointer.y);
        } else {
          for (let step = 1; step <= steps; step += 1) {
            const progress = step / steps;
            const x = lastDrawPointer.x + (currentPointer.x - lastDrawPointer.x) * progress;
            const y = lastDrawPointer.y + (currentPointer.y - lastDrawPointer.y) * progress;
            illuminateNearbyDots(time, x, y);
          }
        }

        lastDrawPointer = currentPointer;
      } else {
        lastDrawPointer = null;
      }

      context.clearRect(0, 0, canvas.width / (window.devicePixelRatio || 1), canvas.height / (window.devicePixelRatio || 1));
      for (const [key, dot] of dots) {
        drawDot(dot, time);
        if (time - dot.lastSeenAt > dotLifetime) dots.delete(key);
      }
      context.globalAlpha = 1;

      if (hasPointer || dots.size) frame = window.requestAnimationFrame(draw);
    }

    function followPointer(event) {
      const bounds = canvas.getBoundingClientRect();
      if (
        event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom
      ) {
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

    window.addEventListener("resize", resize);
    document.addEventListener("pointermove", followPointer);
    window.addEventListener("pointerleave", () => {
      hasPointer = false;
      lastDrawPointer = null;
      requestDraw();
    });
    resize();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialize, { once: true });
  } else {
    initialize();
  }
})();
