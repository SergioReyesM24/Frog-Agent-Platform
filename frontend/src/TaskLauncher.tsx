import { useEffect, useRef, useState } from "react";
import { SearchSelect } from "./SearchControls";
import { ArrowUpRight, BookOpen, ChevronDown, Plus } from "lucide-react";

type Options = {repositories: string[]; workflows: string[]};
type Admission = {task_id: string; execution_id: string; status: string};

export function TaskLauncher({onAccessChange, onCreated}: {onAccessChange: (value: boolean) => void; onCreated: (value: Admission) => void}) {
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
      setMessage(`Tarea ${created.task_id} aceptada: ${created.status}.`); onCreated(created);
    } catch (reason) { setMessage((reason as Error).message || "Respuesta incierta. Reintenta con el mismo contenido para conservar la clave."); }
    finally { inFlight.current = false; setBusy(false); }
  }
  return <section className={`task-launcher ${open ? "is-open" : ""}`} aria-label="Lanzar tarea nativa">
    <div className="task-launcher-bar"><div className="task-launcher-actions"><button className="api-button api-button-primary" type="button" disabled={enabled !== true} aria-expanded={open} onClick={() => setOpen(value => !value)}><Plus size={15} />Nueva tarea</button>{enabled === false && <span className="task-launcher-state"><i />Pendiente de configurar</span>}{enabled === false && <a className="task-configure" href="/setup">Configurar API <ArrowUpRight size={13} /></a>}</div><a className="task-docs-link" href="/docs"><BookOpen size={14} />Guía de la API <ArrowUpRight size={13} /></a></div>
    {enabled === false && <details className="task-launcher-help"><summary>Qué necesitas para empezar <ChevronDown size={12} /></summary><p>La API nativa no está configurada. Requiere Docker y workflows permitidos.</p></details>}
    {open && <>
      {needsLogin ? <div className="task-session-notice"><p>Inicia sesión en Frog para crear tareas con tus permisos.</p><a className="api-button api-button-primary" href="/admin/login?next=/runs">Iniciar sesión en Frog</a></div>
        : !options ? <p role="status">Cargando opciones de la tarea…</p> : <form onSubmit={event => {event.preventDefault(); void submit();}}>
          <div className="task-launcher-fields"><SearchSelect label="Repositorio de la tarea" value={repository} options={(options?.repositories || []).map(value => ({value, label: value}))} onChange={setRepository} required disabled={busy} />
            <SearchSelect label="Workflow" value={workflow} options={(options?.workflows || []).map(value => ({value, label: value}))} onChange={setWorkflow} required disabled={busy} />
            <label>Título de la tarea<input value={title} onChange={event => setTitle(event.target.value)} maxLength={300} required disabled={busy} /></label></div>
          <label>Instrucciones<textarea value={instructions} onChange={event => setInstructions(event.target.value)} maxLength={100000} required disabled={busy} rows={5} /></label>
          {!options?.workflows.length && <p role="status">No hay workflows nativos publicados. Configura routing.by_source_and_type.native_api.</p>}
          <div className="provider-actions"><button className="repository-button" type="submit" disabled={busy || !repository || !workflow}>{busy ? "Admitiendo…" : "Lanzar tarea"}</button>{" "}<button className="repository-button secondary" type="button" disabled={busy} onClick={() => setOpen(false)}>Cerrar</button></div>
        </form>}
    </>}
    {message && <p role="status">{message}</p>}
  </section>;
}
