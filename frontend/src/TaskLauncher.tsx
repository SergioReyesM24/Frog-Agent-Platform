import { useEffect, useRef, useState } from "react";
import { SearchSelect } from "./SearchControls";
import { ArrowUpRight, BookOpen, ChevronDown, Plus } from "lucide-react";

type Options = {repositories: string[]; workflows: string[]};
type Admission = {task_id: string; execution_id: string; status: string};

export function TaskLauncher({token, onToken, onCreated}: {token: string; onToken: (value: string) => void; onCreated: (value: Admission) => void}) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [open, setOpen] = useState(false);
  const [credential, setCredential] = useState("");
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
    fetch("/api/documentation/native-tasks", {signal: controller.signal}).then(async response => {
      if (!response.ok) throw new Error();
      const value = await response.json(); setEnabled(Boolean(value.native_enabled));
    }).catch(() => { if (!controller.signal.aborted) setMessage("No se pudo comprobar la disponibilidad. Recarga para reintentar."); });
    return () => controller.abort();
  }, []);
  async function connect() {
    if (inFlight.current) return;
    inFlight.current = true; setBusy(true); setMessage("");
    try {
      const response = await fetch("/api/tasks/options", {headers: {Authorization: `Bearer ${credential}`}});
      if (!response.ok) throw new Error(response.status === 401 ? "Token de cliente nativo incorrecto." : "No se pueden consultar las opciones autorizadas.");
      const value: Options = await response.json();
      setOptions(value); setRepository(value.repositories[0] || ""); setWorkflow(value.workflows[0] || "");
      onToken(credential); setCredential("");
    } catch (reason) { setMessage((reason as Error).message); }
    finally { inFlight.current = false; setBusy(false); }
  }
  async function submit() {
    if (inFlight.current) return;
    const body = JSON.stringify({title: title.trim(), instructions: instructions.trim(), repository, workflow});
    if (!title.trim() || !instructions.trim() || !repository || !workflow) { setMessage("Completa título, instrucciones, repositorio y workflow."); return; }
    if (new TextEncoder().encode(body).length > 128 * 1024) { setMessage("La solicitud supera 128 KiB. Reduce las instrucciones."); return; }
    if (admission.current?.body !== body) admission.current = {body, key: crypto.randomUUID()};
    inFlight.current = true; setBusy(true); setMessage("");
    try {
      const response = await fetch("/api/tasks", {method: "POST", headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json", "Idempotency-Key": admission.current.key}, body});
      if (!response.ok) throw new Error(response.status === 503 ? "Admisión temporalmente no disponible. Reintenta cuando termine la activación; se conserva la clave." : `No se pudo admitir la tarea (HTTP ${response.status}). Revisa los datos o la conexión; se conserva la clave para reintentar.`);
      const created: Admission = await response.json();
      setTitle(""); setInstructions(""); admission.current = null;
      setMessage(`Tarea ${created.task_id} aceptada: ${created.status}.`); onCreated(created);
    } catch (reason) { setMessage((reason as Error).message || "Respuesta incierta. Reintenta con el mismo contenido para conservar la clave."); }
    finally { inFlight.current = false; setBusy(false); }
  }
  return <section className={`task-launcher ${open ? "is-open" : ""}`} aria-label="Lanzar tarea nativa">
    <div className="task-launcher-bar"><div className="task-launcher-actions"><button className="api-button api-button-primary" type="button" disabled={enabled !== true} aria-expanded={open} onClick={() => setOpen(value => !value)}><Plus size={15} />{token ? "Nueva tarea · Cliente conectado" : "Nueva tarea"}</button>{enabled === false && <span className="task-launcher-state"><i />Pendiente de configurar</span>}{enabled === false && <a className="task-configure" href="/setup">Configurar API <ArrowUpRight size={13} /></a>}</div><a className="task-docs-link" href="/docs"><BookOpen size={14} />Guía de la API <ArrowUpRight size={13} /></a></div>
    {enabled === false && <details className="task-launcher-help"><summary>Qué necesitas para empezar <ChevronDown size={12} /></summary><p>La API nativa no está configurada. Requiere Docker, token de cliente y workflows permitidos.</p></details>}
    {open && <>
      {!token ? <form onSubmit={event => {event.preventDefault(); void connect();}}><label>Token de cliente nativo<input type="password" value={credential} onChange={event => setCredential(event.target.value)} autoComplete="off" required disabled={busy} /></label><p className="muted">Se conserva solo en memoria hasta recargar. Usa el token de la API nativa.</p><button className="repository-button" type="submit" disabled={busy}>Conectar cliente</button></form>
        : <form onSubmit={event => {event.preventDefault(); void submit();}}>
          <div className="task-launcher-fields"><SearchSelect label="Repositorio de la tarea" value={repository} options={(options?.repositories || []).map(value => ({value, label: value}))} onChange={setRepository} required disabled={busy} />
            <SearchSelect label="Workflow" value={workflow} options={(options?.workflows || []).map(value => ({value, label: value}))} onChange={setWorkflow} required disabled={busy} />
            <label>Título de la tarea<input value={title} onChange={event => setTitle(event.target.value)} maxLength={300} required disabled={busy} /></label></div>
          <label>Instrucciones<textarea value={instructions} onChange={event => setInstructions(event.target.value)} maxLength={100000} required disabled={busy} rows={5} /></label>
          {!options?.workflows.length && <p role="status">No hay workflows nativos publicados. Configura routing.by_source_and_type.native_api.</p>}
          <div className="provider-actions"><button className="repository-button" type="submit" disabled={busy || !repository || !workflow}>{busy ? "Admitiendo…" : "Lanzar tarea"}</button>{" "}<button className="repository-button secondary" type="button" disabled={busy} onClick={() => {onToken(""); setOptions(null); admission.current = null;}}>Desconectar cliente</button></div>
        </form>}
    </>}
    {message && <p role="status">{message}</p>}
  </section>;
}
