import { useEffect, useId, useRef } from "react";
import type { CSSProperties } from "react";

const rowHeight = 28;
const rowSpacings = [40, 24, 32, 28, 36, 22, 44];
const rowCount = rowSpacings.length;
const columnCount = 40;
const openingDuration = 550;
const hoverRadius = rowHeight / 2;

// A fixed, repeatable motif keeps the background independent of React renders.
const rowMarks = Array.from({ length: rowCount }, (_, row) =>
  Array.from({ length: columnCount }, (_, column) => {
    const seed = (column * 17 + row * 31) % 23;
    const density = [7, 15, 21, 23, 21, 15, 7][row];
    return seed < density ? column * rowSpacings[row] + 12 : null;
  }).filter((x): x is number => x !== null),
);

function SignalBand() {
  const bandRef = useRef<HTMLDivElement>(null);
  const patternRefs = useRef<(SVGSVGElement | null)[]>([]);
  const fillGroups = useRef<(SVGGElement | null)[]>([]);
  const patternId = useId();

  useEffect(() => {
    const band = bandRef.current!;
    const pointer = window.matchMedia("(hover: hover) and (pointer: fine)");
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const segments = new Map<string, {
      fill: SVGRectElement; opening: Animation; startedAt: number; closing?: Animation;
    }>();

    function reset() {
      segments.forEach(({ fill, opening, closing }) => {
        opening.cancel();
        closing?.cancel();
        fill.remove();
      });
      segments.clear();
    }

    function releaseExcept(hovered: Set<string>) {
      segments.forEach((segment, key) => {
        if (hovered.has(key) || segment.closing) return;
        segment.fill.dataset.state = "closing";
        // Finish opening before holding and wiping from left to right. A separate
        // clip animation preserves the opening transform when the mouse moves fast.
        const closing = segment.fill.animate([
          { clipPath: "inset(0 0 0 0) fill-box" },
          { clipPath: "inset(0 0 0 100%) fill-box" },
        ], {
          delay: Math.max(0, openingDuration - (performance.now() - segment.startedAt)) + 650,
          duration: 1300, easing: "ease-in-out", fill: "both",
        });
        segment.closing = closing;
        closing.onfinish = () => {
          if (segment.closing !== closing) return;
          segment.opening.cancel();
          closing.cancel();
          segment.fill.remove();
          segments.delete(key);
        };
      });
    }

    function clear() {
      if (!pointer.matches || motion.matches) reset();
      else releaseExcept(new Set());
    }

    function illuminate(row: number, start: number, end: number, hovered: Set<string>) {
      const key = `${row}:${start}`;
      hovered.add(key);
      const existing = segments.get(key);
      if (existing) {
        existing.closing?.cancel();
        existing.closing = undefined;
        existing.fill.dataset.state = "active";
        return;
      }
      const fill = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      fill.setAttribute("class", "platform-signal-fill");
      fill.setAttribute("x", String(start));
      fill.setAttribute("y", "8");
      fill.setAttribute("width", String(end - start));
      fill.setAttribute("height", "12");
      fill.dataset.state = "active";
      fillGroups.current[row]!.append(fill);
      const opening = fill.animate([{ transform: "scaleX(0)" }, { transform: "scaleX(1)" }], {
        duration: openingDuration, easing: "ease-out", fill: "forwards",
      });
      segments.set(key, { fill, opening, startedAt: performance.now() });
    }

    function followPointer(event: PointerEvent) {
      if (!pointer.matches || motion.matches || event.pointerType === "touch") return clear();
      const bounds = band.getBoundingClientRect();
      const x = event.clientX - bounds.left;
      const y = event.clientY - bounds.top;
      // Transparent page containers must not block interaction with the motif.
      if (x < 0 || x > bounds.width || y < 0 || y >= bounds.height
        || !(event.target instanceof Element)
        || event.target.closest("button, a, input, select, textarea, [role='button']")) return clear();
      const hovered = new Set<string>();
      rowMarks.forEach((positions, row) => {
        if (Math.abs(y - (row * rowHeight + 14)) > hoverRadius) return;
        // Each row moves independently; use its actual translation for hit testing.
        const localX = event.clientX - patternRefs.current[row]!.getBoundingClientRect().left;
        const tileWidth = rowSpacings[row] * columnCount;
        const tile = Math.floor(localX / tileWidth);
        const candidates = [-1, 0, 1].flatMap(offset => positions.map(mark => mark + (tile + offset) * tileWidth));
        for (let index = 1; index < candidates.length; index += 1) {
          const start = candidates[index - 1];
          const end = candidates[index];
          if (start <= localX && end > localX) illuminate(row, start, end, hovered);
        }
      });
      releaseExcept(hovered);
    }

    document.addEventListener("pointermove", followPointer, { passive: true });
    document.addEventListener("pointerleave", clear);
    window.addEventListener("blur", clear);
    window.addEventListener("resize", clear);
    window.addEventListener("scroll", clear, { passive: true });
    pointer.addEventListener("change", clear);
    motion.addEventListener("change", clear);
    return () => {
      reset();
      document.removeEventListener("pointermove", followPointer);
      document.removeEventListener("pointerleave", clear);
      window.removeEventListener("blur", clear);
      window.removeEventListener("resize", clear);
      window.removeEventListener("scroll", clear);
      pointer.removeEventListener("change", clear);
      motion.removeEventListener("change", clear);
    };
  }, []);

  return <div ref={bandRef} className="platform-signal-band" aria-hidden="true" style={{
    "--signal-height": `${rowCount * rowHeight}px`,
  } as CSSProperties}>
    {rowMarks.map((positions, row) => <svg key={row}
      ref={element => { patternRefs.current[row] = element; }}
      className="platform-signal-pattern" width="100%" height={rowHeight}
      style={{
        top: row * rowHeight,
        "--signal-tile-width": `${rowSpacings[row] * columnCount}px`,
        animationDirection: row % 2 === 0 ? "normal" : "reverse",
      } as CSSProperties}>
      <defs>
        <pattern id={`${patternId}-${row}`} width={rowSpacings[row] * columnCount} height={rowHeight} patternUnits="userSpaceOnUse">
          <path d={positions.map(x => `M${x} 8v12`).join(" ")} fill="none" stroke="currentColor" strokeWidth="2" />
          {row === 1 && <path d="M172 14h14m-7-7v14" fill="none" stroke="currentColor" strokeWidth="2" />}
          {row === 5 && <path d="M346 20V8h-12m0 12 12-12" fill="none" stroke="currentColor" strokeWidth="2" />}
          {row === 2 && <circle cx="654" cy="14" r="5" fill="currentColor" />}
        </pattern>
      </defs>
      <rect className="platform-signal-motif" width="100%" height="100%" fill={`url(#${patternId}-${row})`} />
      <g ref={element => { fillGroups.current[row] = element; }} />
    </svg>)}
  </div>;
}

export { SignalBand };
