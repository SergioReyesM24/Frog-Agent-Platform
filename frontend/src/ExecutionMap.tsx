import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent,
} from "react";
import "./execution-map.css";

type Run = Record<string, any>;
type Point = { x: number; y: number };
type Camera = Point & { zoom: number };

function curvedConnection(from: Point, to: Point) {
  const controlX = (from.x + to.x) / 2 - (to.y - from.y) * 0.18;
  const controlY = (from.y + to.y) / 2 + (to.x - from.x) * 0.18;
  return `M ${from.x} ${from.y} Q ${controlX} ${controlY} ${to.x} ${to.y}`;
}

function ExecutionMap({
  runs,
  repositories,
  href,
}: {
  runs: Run[];
  repositories: string[];
  href: (run: Run) => string | undefined;
}) {
  const viewport = useRef<HTMLDivElement>(null);
  const pointers = useRef(new Map<number, Point>());
  const moved = useRef(false);
  const [dragging, setDragging] = useState(false);
  const [camera, setCamera] = useState<Camera>({ x: 0, y: 0, zoom: 0.75 });
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const groups = useMemo(() => {
    const names = [
      ...new Set([
        ...repositories,
        ...runs.map(
          (run) => run.repository_key || run.repository || "Sin repositorio",
        ),
      ]),
    ].sort();
    return names.map((name, index) => {
      const angle = (index * Math.PI * 2) / names.length - Math.PI / 2;
      const radius = Math.max(260, names.length * 47);
      return {
        name,
        angle,
        x: Math.cos(angle) * radius,
        y: Math.sin(angle) * radius,
        runs: runs.filter(
          (run) =>
            (run.repository_key || run.repository || "Sin repositorio") ===
            name,
        ),
      };
    });
  }, [repositories, runs]);

  function zoomAt(factor: number, point: Point = { x: 0, y: 0 }) {
    setCamera((previous) => {
      const zoom = Math.max(0.2, Math.min(2, previous.zoom * factor));
      const ratio = zoom / previous.zoom;
      return {
        zoom,
        x: point.x - (point.x - previous.x) * ratio,
        y: point.y - (point.y - previous.y) * ratio,
      };
    });
  }

  useEffect(() => {
    const element = viewport.current;
    if (!element) return;
    const wheel = (event: WheelEvent) => {
      event.preventDefault();
      const bounds = element.getBoundingClientRect();
      zoomAt(Math.exp(-event.deltaY * 0.002), {
        x: event.clientX - bounds.left - bounds.width / 2,
        y: event.clientY - bounds.top - bounds.height / 2,
      });
    };
    element.addEventListener("wheel", wheel, { passive: false });
    return () => element.removeEventListener("wheel", wheel);
  }, []);

  function pointerDown(event: PointerEvent<HTMLDivElement>) {
    if ((event.target as Element).closest("button,a") || event.button !== 0)
      return;
    pointers.current.set(event.pointerId, {
      x: event.clientX,
      y: event.clientY,
    });
    moved.current = false;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    setDragging(true);
  }
  function pointerMove(event: PointerEvent<HTMLDivElement>) {
    const before = pointers.current.get(event.pointerId);
    if (!before) return;
    const points = [...pointers.current.values()];
    const previousDistance =
      points.length === 2
        ? Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y)
        : 0;
    pointers.current.set(event.pointerId, {
      x: event.clientX,
      y: event.clientY,
    });
    moved.current ||=
      Math.hypot(event.clientX - before.x, event.clientY - before.y) > 2;
    if (previousDistance > 0) {
      const next = [...pointers.current.values()];
      const bounds = event.currentTarget.getBoundingClientRect();
      zoomAt(
        Math.hypot(next[0].x - next[1].x, next[0].y - next[1].y) /
          previousDistance,
        {
          x: (next[0].x + next[1].x) / 2 - bounds.left - bounds.width / 2,
          y: (next[0].y + next[1].y) / 2 - bounds.top - bounds.height / 2,
        },
      );
    } else
      setCamera((previous) => ({
        ...previous,
        x: previous.x + event.clientX - before.x,
        y: previous.y + event.clientY - before.y,
      }));
  }
  function pointerUp(event: PointerEvent<HTMLDivElement>) {
    pointers.current.delete(event.pointerId);
    if (event.currentTarget.hasPointerCapture?.(event.pointerId))
      event.currentTarget.releasePointerCapture(event.pointerId);
    setDragging(pointers.current.size > 0);
  }

  return (
    <div
      className="execution-map"
      ref={viewport}
      role="region"
      aria-label="Mapa de repositorios y ejecuciones"
      data-dragging={dragging}
      onPointerDown={pointerDown}
      onPointerMove={pointerMove}
      onPointerUp={pointerUp}
      onPointerCancel={pointerUp}
      onClickCapture={(event) => {
        if (moved.current) {
          event.preventDefault();
          event.stopPropagation();
          moved.current = false;
        }
      }}
    >
      <div className="graph-controls" aria-label="Controles del mapa">
        <button
          type="button"
          aria-label="Ampliar mapa"
          onClick={() => zoomAt(1.2)}
        >
          +
        </button>
        <button
          type="button"
          aria-label="Reducir mapa"
          onClick={() => zoomAt(1 / 1.2)}
        >
          −
        </button>
        <button
          type="button"
          onClick={() => setCamera({ x: 0, y: 0, zoom: 0.75 })}
        >
          Centrar mapa
        </button>
      </div>
      <div
        className="graph-scene"
        style={{
          transform: `translate(${camera.x}px, ${camera.y}px) scale(${camera.zoom})`,
        }}
      >
        <div className="graph-node graph-root">
          <img src="/ui-assets/frog-agent-mark.png" alt="" />
          <strong>Frog</strong>
        </div>
        {groups.map((node) => (
          <div key={node.name}>
            <svg className="graph-lines" aria-hidden="true">
              <path
                className="graph-connection"
                d={curvedConnection({ x: 0, y: 0 }, node)}
              />
            </svg>
            <button
              type="button"
              className="graph-node graph-repository"
              style={{ left: node.x, top: node.y }}
              aria-label={`${node.name} ${node.runs.length} ejecuciones`}
              aria-expanded={expanded.has(node.name)}
              onClick={() =>
                setExpanded((previous) => {
                  const next = new Set(previous);
                  if (!next.delete(node.name)) next.add(node.name);
                  return next;
                })
              }
            >
              <strong>{node.name}</strong>
              <small>{node.runs.length} ejecuciones</small>
            </button>
            {expanded.has(node.name) &&
              node.runs.map((run, index) => {
                const angle =
                  node.angle +
                  (index - (node.runs.length - 1) / 2) *
                    Math.min(0.45, 2 / Math.max(node.runs.length, 1));
                const child = {
                  x:
                    node.x +
                    Math.cos(angle) * (240 + Math.floor(index / 8) * 110),
                  y:
                    node.y +
                    Math.sin(angle) * (240 + Math.floor(index / 8) * 110),
                };
                const style = {
                  left: child.x,
                  top: child.y,
                  "--graph-enter-x": `${(node.x - child.x) * 0.12}px`,
                  "--graph-enter-y": `${(node.y - child.y) * 0.12}px`,
                } as CSSProperties;
                const key =
                  run.execution_id ||
                  `${run.source}:${run.connection_id}:${run.workflow_run_id || run.external_id || index}`;
                const content = (
                  <>
                    <strong>
                      {run.display_name ||
                        run.title ||
                        run.external_id ||
                        run.issue_key ||
                        "Ejecución"}
                    </strong>
                    <small>
                      {run.execution_status ||
                        run.status ||
                        run.workflow_status}
                    </small>
                  </>
                );
                const link = href(run);
                return (
                  <div key={key}>
                    <svg className="graph-lines" aria-hidden="true">
                      <path
                        className="graph-connection"
                        d={curvedConnection(node, child)}
                      />
                    </svg>
                    {link ? (
                      <a
                        className="graph-node graph-execution"
                        style={style}
                        href={link}
                      >
                        {content}
                      </a>
                    ) : (
                      <div className="graph-node graph-execution" style={style}>
                        {content}
                      </div>
                    )}
                  </div>
                );
              })}
          </div>
        ))}
      </div>
      <p className="graph-caption">
        Arrastra para moverte · Rueda o pellizco para ampliar
      </p>
      <div className="graph-legend">
        En espera · En ejecución · Completadas · Fallidas
      </div>
    </div>
  );
}

export { ExecutionMap };
