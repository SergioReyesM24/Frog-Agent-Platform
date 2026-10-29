import { FormEvent, useEffect, useState } from "react";

type Turn = { execution_id: string; status: string; runtime_backend: string; runtime_id: string; validation_status: string; error?: string };
type Conversation = { id: string; work_item: string; repository: string; repository_display_name?: string; provider: string; branch: string; status: string; active_execution_id?: string;
  resume_available: boolean; resume_unavailable_reason?: string;
  messages: { id: number; role: string; content: string; execution_id: string; execution_status?: string }[]; executions: Turn[];
  activity: { execution_id: string; workflow: string; status: string; steps: { step_id: string; step_type: string; status: string; exit_code?: number }[];
    events?: { id: number; payload: { activity: { type: string; summary: string; status: string; output?: string } } }[] }[] };

const unavailable: Record<string, string> = {
  provider_version_incompatible: "La versión del proveedor no es compatible con el checkpoint guardado.",
  work_item_active: "Hay otra ejecución de esta tarea en curso.",
  execution_active: "Hay un turno en curso o pendiente de finalizar.", provider_not_supported: "Este proveedor todavía no admite restauración remota.",
  session_state_missing: "Falta el estado necesario para restaurar la sesión.", checkpoint_missing: "No se guardó el estado de Codex. Esta conversación no se puede reanudar; puedes volver a lanzar la tarea desde el tracker.",
  checkpoint_invalid: "El checkpoint no ha superado la validación de integridad.",
  git_state_not_published: "El último turno no dejó un commit publicado que pueda reconstruirse.", runtime_input_missing: "Falta la configuración portable del runner.",
  provider_configuration_changed: "La configuración del proveedor ha cambiado.", runtime_configuration_changed: "El runtime configurado ha cambiado.",
  local_legacy_resume_only: "Esta ejecución conserva la reanudación local histórica.",
};

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  const body = await response.json();
  if (!response.ok) throw new Error(unavailable[body.detail] || body.detail || "No se pudo completar la solicitud.");
  return body;
}

export function ConversationPage({ sessionId }: { sessionId: string }) {
  const [session, setSession] = useState<Conversation | null>(null);
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [connected, setConnected] = useState(false);
  const [logs, setLogs] = useState<Record<string, { step_id: string; stdout: string; stderr: string; status: string }[]>>({});
  const endpoint = `/api/agent-sessions/${encodeURIComponent(sessionId)}`;

  useEffect(() => {
    let disposed = false;
    const refresh = () => request<Conversation>(endpoint).then(value => {
      if (!disposed) { setSession(value); setError(""); }
    }).catch(reason => { if (!disposed) setError(reason.message); });
    void refresh();
    const source = new EventSource(`${endpoint}/events`);
    source.addEventListener("conversation", event => {
      if (!disposed) { setSession(JSON.parse((event as MessageEvent).data)); setConnected(true); }
    });
    source.onopen = () => { setConnected(true); void refresh(); };
    source.onerror = () => { setConnected(false); void refresh(); };
    return () => { disposed = true; source.close(); };
  }, [endpoint]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (sending || !session?.resume_available || !message.trim()) return;
    setSending(true); setError("");
    try {
      await request(endpoint + "/messages", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" }, body: JSON.stringify({ message }) });
      setMessage("");
      setSession(await request<Conversation>(endpoint));
    } catch (reason) { setError((reason as Error).message); }
    finally { setSending(false); }
  }

  return <main className="shell conversation-page">
    <a className="back" href="/runs">← Volver a ejecuciones</a>
    <div className="monitor-heading conversation-heading"><div><span className="eyebrow">WORKSPACE / CONVERSACIÓN</span><h1>{session?.work_item || "Conversación"}<span className="heading-accent">.</span></h1>
      <p className="muted">{session ? `${session.provider || "Agente"} · ${session.branch || "Rama pendiente"} · ${session.status}` : "Cargando conversación…"}</p>
      {session && <div className="conversation-repository"><span className="repository-mark">⌘</span><span><small>Repositorio</small><strong>{session.repository_display_name || session.repository}</strong></span><code>{session.repository}</code></div>}
    </div><span className={`connection ${connected ? "online" : "offline"}`} role="status">{connected ? "Conectado" : "Reconectando…"}</span></div>
    <div className="conversation-layout"><section className="panel conversation-chat" aria-label="Conversación">
      <div className="conversation-section-title"><div><span className="eyebrow">HISTORIAL</span><h2>Conversación</h2></div><span className="meta">{session?.messages.length || 0} mensajes</span></div>
      <ol className="conversation-messages" aria-live="polite">{session?.messages.map(item => <li key={item.id} className={`conversation-message ${item.role}`}>
        <div className="conversation-message-heading"><span className="conversation-avatar">{item.role === "user" ? "T" : "F"}</span><div><strong>{item.role === "user" ? "Tú" : "Agente"}</strong><small>{item.execution_status || "Turno"}</small></div></div>
        <div className="conversation-message-content">{item.content}</div>
        <a className="conversation-run-link" href={`/runs?execution_id=${encodeURIComponent(item.execution_id)}`}>Ver ejecución <span aria-hidden="true">↗</span></a>
      </li>)}</ol>
      {session?.active_execution_id && <p role="status" className="conversation-running"><span className="conversation-pulse" />El agente está ejecutando el turno…</p>}
      <form className="conversation-composer" onSubmit={submit}><label htmlFor="followup-message">Continúa la conversación</label>
        <textarea id="followup-message" placeholder="Escribe un mensaje…" value={message} maxLength={100000} rows={4}
          disabled={sending || !session?.resume_available} onChange={event => setMessage(event.target.value)} />
        <div className="conversation-composer-footer"><span className="muted">El agente retomará el contexto guardado de Codex.</span><button type="submit" disabled={sending || !session?.resume_available || !message.trim()}>{sending ? "Reanudando…" : "Enviar mensaje"}</button></div>
      </form>
      {session?.resume_unavailable_reason && <p className="conversation-unavailable" role="status"><strong>No se puede reanudar esta conversación</strong><span>{unavailable[session.resume_unavailable_reason] || session.resume_unavailable_reason}</span></p>}
      {error && <p className="conversation-error" role="alert">{error}</p>}
    </section><aside className="conversation-console panel" aria-label="Detalles de ejecución">
      <h2>Actividad y ejecuciones</h2><div className="conversation-console-scroll" role="region" aria-label="Actividad y ejecuciones" tabIndex={0}>{session?.executions.map(turn => <section key={turn.execution_id}>
        <h3><a href={`/runs?execution_id=${encodeURIComponent(turn.execution_id)}`}>{turn.status} · {turn.runtime_backend}</a></h3>
        <p className="muted">Tests: {turn.validation_status}</p>
        {session.activity.filter(activity => activity.execution_id === turn.execution_id).map((activity, index) => <div key={index}>
          <strong>{activity.workflow}</strong><ul>{activity.steps.map((step, stepIndex) => <li key={stepIndex}>
            {step.step_type === "agent" ? "Agente" : "Comando / tests"} · {step.step_id} · {step.status}{step.exit_code != null ? ` · exit ${step.exit_code}` : ""}
          </li>)}</ul><ol className="conversation-tool-activity">{activity.events?.map(event => <li key={event.id}>
            <strong>{{ command: "Comando", tool: "Herramienta", changes: "Cambios", search: "Búsqueda" }[event.payload.activity.type] || "Actividad"}</strong>
            <span> · {event.payload.activity.status}</span><code>{event.payload.activity.summary}</code>
            {event.payload.activity.output && <details><summary>Resultado</summary><pre>{event.payload.activity.output}</pre></details>}
          </li>)}</ol></div>)}
        {turn.error && <p role="alert">{turn.error}</p>}
        <details onToggle={event => {
          if (event.currentTarget.open && !logs[turn.execution_id]) void request<{ steps: typeof logs[string] }>(`/api/executions/${encodeURIComponent(turn.execution_id)}/logs`)
            .then(result => setLogs(current => ({ ...current, [turn.execution_id]: result.steps }))).catch(reason => setError(reason.message));
        }}><summary>Console · logs y resultados</summary>
          {logs[turn.execution_id]?.map((step, index) => <div key={index}><h4>{step.step_id} · {step.status}</h4><pre>{step.stdout || "Sin salida"}</pre>{step.stderr && <pre>{step.stderr}</pre>}</div>)}
        </details>
      </section>)}</div>
    </aside></div>
  </main>;
}
