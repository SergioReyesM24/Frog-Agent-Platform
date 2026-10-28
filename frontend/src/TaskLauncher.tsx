import { useEffect, useId, useRef, useState } from "react";
import { SearchSelect } from "./SearchControls";
import { ArrowUpRight, BookOpen, ChevronDown, Plus, X } from "lucide-react";

type Options = {repositories: string[]; workflows: string[]};
type Admission = {task_id: string; execution_id: string; status: string};

export function TaskLauncher({onAccessChange, onCreated}: {onAccessChange: (value: boolean) => void; onCreated: (value: Admission) => void}) {
  const instructionsId = useId();
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [open, setOpen] = useState(false);
  const [needsLogin, setNeedsLogin] = useState(false);
  const [options, setOptions] = useState<Options | null>(null);
  const [repository, setRepository] = useState("");
  const [workflow, setWorkflow] = useState("");
  const [title, setTitle] = useState("");
  const [instructions, setInstructions] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const drawer = useRef<HTMLDialogElement>(null);
  const admission = useRef<{body: string; key: string} | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const response = await fetch("/api/documentation/native-tasks", {signal: controller.signal});
        if (!response.ok) throw new Error("No se pudo comprobar la disponibilidad del servicio.");
        const value = await response.json(); setEnabled(Boolean(value.native_enabled));
        if (!value.native_enabled) return;
        const allowed = await fetch("/api/tasks/options", {credentials: "same-origin", signal: controller.signal});
        if (allowed.status === 401) {setNeedsLogin(true); onAccessChange(false); return;}
        if (!allowed.ok) throw new Error("No se pudieron cargar los repositorios y workflows permitidos.");
        const next: Options = await allowed.json();
        setOptions(next); setRepository(next.repositories[0] || ""); setWorkflow(next.workflows[0] || ""); onAccessChange(true);
      } catch (reason) { if (!controller.signal.aborted) setMessage((reason as Error).message); }
    }
    void load(); return () => controller.abort();
  }, [onAccessChange]);
  useEffect(() => {
    const dialog = drawer.current;
    if (!dialog) return;
    if (!open) { if (dialog.open) dialog.close(); return; }
    if (!dialog.open) dialog.showModal();
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { document.body.style.overflow = previous; };
  }, [open]);
  async function submit() {
    if (inFlight.current) return;
    const body = JSON.stringify({title: title.trim(), instructions: instructions.trim(), repository, workflow});
    if (!title.trim() || !instructions.trim() || !repository || !workflow) { setMessage("Completa título, instrucciones, repositorio y workflow."); return; }
    if (new TextEncoder().encode(body).length > 128 * 1024) { setMessage("La solicitud supera 128 KiB. Reduce las instrucciones."); return; }
    if (admission.current?.body !== body) admission.current = {body, key: crypto.randomUUID()};
    inFlight.current = true; setBusy(true); setMessage("");
    try {
      const response = await fetch("/api/tasks", {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json", "Idempotency-Key": admission.current.key}, body});
      if (response.status === 401) {setNeedsLogin(true); onAccessChange(false); throw new Error("Tu sesión ha caducado. Inicia sesión en Frog para continuar.");}
      if (!response.ok) throw new Error(response.status === 503 ? "Admisión temporalmente no disponible. Reintenta cuando termine la activación; se conserva la clave." : `No se pudo admitir la tarea (HTTP ${response.status}). Revisa los datos o la conexión; se conserva la clave para reintentar.`);
      const created: Admission = await response.json();
      setTitle(""); setInstructions(""); admission.current = null;
      setMessage("Tarea creada. Ya aparece en el tablero."); setOpen(false); onCreated(created);
    } catch (reason) { setMessage((reason as Error).message || "Respuesta incierta. Reintenta con el mismo contenido para conservar la clave."); }
    finally { inFlight.current = false; setBusy(false); }
  }
  return <section className={`task-launcher ${open ? "is-open" : ""}`} aria-label="Lanzar tarea nativa">
    <div className="task-launcher-bar"><div className="task-launcher-actions"><button className="api-button api-button-primary" type="button" disabled={enabled !== true} aria-expanded={open} onClick={() => {setMessage(""); setOpen(true);}}><Plus size={15} />Nueva tarea</button>{enabled === false && <span className="task-launcher-state"><i />Pendiente de configurar</span>}{enabled === false && <a className="task-configure" href="/setup">Configurar API <ArrowUpRight size={13} /></a>}</div><a className="task-docs-link" href="/docs"><BookOpen size={14} />Guía de la API <ArrowUpRight size={13} /></a></div>
    {enabled === false && <details className="task-launcher-help"><summary>Qué necesitas para empezar <ChevronDown size={12} /></summary><p>La API nativa no está configurada. Requiere Docker y workflows permitidos.</p></details>}
    <dialog ref={drawer} className="task-drawer" aria-labelledby="task-drawer-title"
      onCancel={event => {event.preventDefault(); if (!busy) setOpen(false);}}
      onClick={event => {
        if (busy || event.target !== event.currentTarget) return;
        const box = event.currentTarget.getBoundingClientRect();
        if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) setOpen(false);
      }}>
      <header className="task-drawer-header"><div><span className="eyebrow">KANBAN / CREAR</span><h2 id="task-drawer-title">Nueva tarea</h2><p>Define el trabajo para tus agentes.</p></div><button type="button" aria-label="Cerrar nueva tarea" disabled={busy} onClick={() => setOpen(false)}><X size={20} /></button></header>
      {open && (needsLogin ? <div className="task-session-notice"><p>Inicia sesión en Frog para crear tareas con tus permisos.</p><a className="api-button api-button-primary" href="/admin/login?next=/runs">Iniciar sesión en Frog</a></div>
        : !options ? <p role="status">Cargando opciones de la tarea…</p> : <form onSubmit={event => {event.preventDefault(); void submit();}}>
          <div className="task-drawer-body"><label>Título de la tarea<input autoFocus value={title} onChange={event => setTitle(event.target.value)} maxLength={300} placeholder="¿Qué quieres resolver?" required disabled={busy} /></label>
          <div className="task-launcher-fields"><SearchSelect label="Repositorio de la tarea" value={repository} options={(options?.repositories || []).map(value => ({value, label: value}))} onChange={setRepository} required disabled={busy} />
            <SearchSelect label="Workflow" value={workflow} options={(options?.workflows || []).map(value => ({value, label: value}))} onChange={setWorkflow} required disabled={busy} />
          </div>
          <label><span id={instructionsId}>Instrucciones</span><textarea aria-labelledby={instructionsId} value={instructions} onChange={event => setInstructions(event.target.value)} maxLength={100000} required disabled={busy} rows={8} placeholder="Describe el objetivo y cómo comprobar que está terminado…" /></label>
          {!options?.workflows.length && <p role="status">No hay workflows nativos publicados. Configura routing.by_source_and_type.native_api.</p>}
          {message && <p className="task-drawer-message" role="status">{message}</p>}</div>
          <footer className="task-drawer-footer"><button className="repository-button" type="submit" disabled={busy || !repository || !workflow}>{busy ? "Admitiendo…" : "Lanzar tarea"}</button>{" "}<button className="repository-button secondary" type="button" disabled={busy} onClick={() => setOpen(false)}>Cancelar</button></footer>
        </form>)}
    </dialog>
    {!open && message && <p className="task-created-notice" role="status">{message}</p>}
  </section>;
}
