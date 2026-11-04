import {EvaluationEvidence} from "./EvaluationEvidence";
import { useEffect, useRef, useState } from "react";
import { MarkdownReport } from "./MarkdownReport";

type Environment = {id: string; url?: string | null; ci?: {url_templates: string[]}; timeout_minutes: number};
type Snapshot = {title: string; url: string; description: string; head_sha: string; base_sha: string; changed_files: string[]; diff_truncated: boolean};
type History = {id: string; created_at: string; pull_request: number; head_sha: string; status: string; outcome: string | null};
type Evaluation = History & {repository: string; pr: Snapshot; input: {head_sha: string; environment: Environment; criteria: {id: string; description: string}[]}; criteria_hash: string; task_context: string; revision_current: boolean | null; error: string | null; report: string | null; result: {criteria: {id: string; outcome: string; expected: string; observed: string; evidence: string}[]} | null; execution: {status: string; runtime_execution_id?: string; execution_id?: string; workflow_run_id?: number} | null};

async function api<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api/change-evaluations${path}`, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(response.status === 401 ? "Inicia sesión en Frog para consultar y lanzar evaluaciones." : typeof data.detail === "string" ? data.detail : "No se pudo completar la evaluación.");
  return data;
}

const labels: Record<string, string> = {WAITING_FOR_DEPLOYMENT: "Esperando notificación del CI", WAITING_FOR_ENVIRONMENT: "Esperando el entorno", QUEUED: "En cola", RUNNING: "Evaluando", COMPLETED: "Finalizada", FAILED: "Fallo de ejecución", STALE: "Resultado sin vigencia", PASS: "Cumple", FAIL: "No cumple", INCONCLUSIVE: "Inconcluso"};

export function ChangeEvaluationPanel({repository, initialPr = "", close}: {repository: string; initialPr?: string; close: () => void}) {
  const [environments, setEnvironments] = useState<Environment[]>([]);
  const [environment, setEnvironment] = useState("");
  const [pr, setPr] = useState(initialPr);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [task, setTask] = useState("");
  const [criteria, setCriteria] = useState("");
  const [history, setHistory] = useState<History[]>([]);
  const [selected, setSelected] = useState<Evaluation | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [download, setDownload] = useState("");
  const admission = useRef<{hash: string; id: string} | null>(null);
  const query = `?${new URLSearchParams({repository})}`;

  useEffect(() => {
    let active = true;
    Promise.all([api<{environments: Environment[]}>(`/options${query}`), api<History[]>(query)])
      .then(([options, rows]) => {if (active) {setEnvironments(options.environments); setEnvironment(options.environments[0]?.id || ""); setHistory(rows);}})
      .catch(reason => {if (active) setError(reason.message);})
      .finally(() => {if (active) setLoading(false);});
    return () => {active = false;};
  }, [query]);

  useEffect(() => {
    if (!selected || !["WAITING_FOR_DEPLOYMENT", "WAITING_FOR_ENVIRONMENT", "QUEUED", "RUNNING"].includes(selected.status)) return;
    let active = true;
    const timer = window.setInterval(() => {
      api<Evaluation>(`/${selected.id}`).then(value => {if (active) {setSelected(value); setError("");}}).catch(reason => {if (active) setError(reason.message);});
      api<History[]>(query).then(rows => {if (active) setHistory(rows);}).catch(() => {});
    }, 3000);
    return () => {active = false; window.clearInterval(timer);};
  }, [selected?.id, selected?.status, query]);

  useEffect(() => {
    if (!selected?.report) {setDownload(""); return;}
    const url = URL.createObjectURL(new Blob([selected.report], {type: "text/markdown;charset=utf-8"}));
    setDownload(url);
    return () => URL.revokeObjectURL(url);
  }, [selected?.report]);

  async function preview() {
    setBusy(true); setError(""); setSnapshot(null);
    try {
      const value = await api<Snapshot>(`/preview?${new URLSearchParams({repository, pull_request: pr})}`);
      setSnapshot(value); setTask(value.description);
    } catch (reason) {setError((reason as Error).message);} finally {setBusy(false);}
  }

  async function launch() {
    if (!snapshot) return;
    setBusy(true); setError("");
    const body = {repository, pull_request: Number(pr), expected_head_sha: snapshot.head_sha,
      environment, task_context: task, criteria: criteria.split("\n").map(value => value.trim()).filter(Boolean).map((description, index) => ({id: `AC${String(index + 1).padStart(2, "0")}`, description}))};
    const hash = JSON.stringify(body);
    if (admission.current?.hash !== hash) admission.current = {hash, id: Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, "0")).join("")};
    try {
      const value = await api<Evaluation>("", {...body, id: admission.current.id});
      setSelected(value); setHistory(await api<History[]>(query));
    } catch (reason) {setError((reason as Error).message);} finally {setBusy(false);}
  }

  const execution = selected?.execution;
  const executionId = execution?.runtime_execution_id || execution?.execution_id;
  const logs = executionId ? `/runs?${new URLSearchParams({repository, execution_id: executionId})}` : execution?.workflow_run_id ? `/runs?run_id=${execution.workflow_run_id}` : `/runs?${new URLSearchParams({repository})}`;

  return <section className="repository-evaluation" aria-labelledby="evaluation-title">
    <div className="repository-section-heading"><div><h2 id="evaluation-title">Evaluar cambio · {repository}</h2><p className="repository-muted">Comprueba la aplicación desplegada frente a los criterios de la tarea. El resultado es informativo.</p></div><button type="button" className="repository-button secondary" onClick={close}>Cerrar evaluación</button></div>
    {loading && <p role="status">Cargando entornos e historial…</p>}
    {error && <p className="api-feedback" role="alert">{error}{error.startsWith("Inicia sesión") && <> <a href="/admin/login?next=/repositories">Iniciar sesión</a></>}</p>}
    {!loading && <>
      {!environments.length ? <p className="repository-notice">Este repositorio todavía no tiene entornos de evaluación configurados. Configura evaluation.environments en sus ajustes.</p> : <form onSubmit={event => {event.preventDefault(); void launch();}}>
        <div className="repository-evaluation-fields"><label>Número de PR<input type="number" min="1" value={pr} onChange={event => {setPr(event.target.value); setSnapshot(null);}} required /></label><button type="button" className="repository-button secondary" disabled={busy || !pr} onClick={() => void preview()}>Consultar cambio</button><label>Entorno<select value={environment} onChange={event => setEnvironment(event.target.value)}>{environments.map(item => <option key={item.id} value={item.id}>{item.id}</option>)}</select></label></div>
        <p className="repository-muted">{environments.find(item => item.id === environment)?.url || "El CI notificará la URL para esta PR y commit."}</p>
        {snapshot && <><p><a href={snapshot.url} target="_blank" rel="noreferrer">{snapshot.title}</a></p><p className="repository-evaluation-sha">Commit que se evaluará: <code>{snapshot.head_sha}</code></p><p className="repository-muted">{snapshot.changed_files.length} archivos en el cambio{snapshot.diff_truncated ? " · Vista del diff limitada; el agente dispone del repositorio en este commit." : "."}</p><label>Contexto y objetivo de la tarea<textarea rows={5} value={task} onChange={event => setTask(event.target.value)} required maxLength={12000} /></label><label>Criterios de aceptación · uno por línea<textarea rows={5} placeholder="Al seleccionar cinco unidades, la justificación pasa a ser obligatoria." value={criteria} onChange={event => setCriteria(event.target.value)} required /></label><p className="repository-muted">El commit, el contexto y los criterios quedan guardados al lanzar. El entorno fijo debe exponer /deployment; en modo CI se espera la notificación autenticada del despliegue.</p><button type="submit" className="repository-button" disabled={busy || !task.trim() || !criteria.trim()}>{busy ? "Guardando…" : "Lanzar evaluación"}</button></>}
      </form>}
      <h3>Historial de evaluaciones</h3>
      {selected && !["WAITING_FOR_DEPLOYMENT", "WAITING_FOR_ENVIRONMENT", "QUEUED", "RUNNING"].includes(selected.status) && <button type="button" className="repository-button secondary" onClick={() => {admission.current = null; setSelected(null);}}>Preparar nueva evaluación</button>}
      {!history.length && <p className="repository-muted">Todavía no hay evaluaciones de cambios.</p>}
      {history.map(row => <div className="repository-history-row" key={row.id}><div className="repository-history-copy"><strong>PR #{row.pull_request} · {row.head_sha.slice(0, 12)}</strong><small>{new Date(row.created_at).toLocaleString("es-ES")} · {labels[row.status] || row.status}{row.outcome ? ` · ${labels[row.outcome]}` : ""}</small></div><button type="button" className="repository-button secondary" onClick={() => {setError(""); api<Evaluation>(`/${row.id}`).then(setSelected).catch(reason => setError(reason.message));}}>Abrir evaluación</button></div>)}
      {selected && <article aria-label="Resultado de evaluación"><h3>PR #{selected.pull_request} · {labels[selected.status] || selected.status}</h3><p>Resultado funcional: <strong>{selected.outcome ? labels[selected.outcome] : ["FAILED", "STALE"].includes(selected.status) ? "Sin resultado" : "Pendiente"}</strong> · Ejecución del agente: {execution?.status || "Pendiente"}</p><p className="repository-evaluation-sha">Commit: <code>{selected.input.head_sha}</code></p><p className="repository-muted">Entorno: {selected.input.environment.url || "Pendiente de notificación del CI"}</p>{selected.revision_current === false && <p role="status" className="repository-notice">La PR ha cambiado o está cerrada. Este resultado pertenece a una revisión anterior.</p>}{selected.revision_current === null && <p role="status">No se ha podido comprobar si la revisión sigue vigente.</p>}{selected.error && <p role="status">{selected.error}</p>}<details><summary>Contexto y criterios guardados</summary><p>{selected.task_context}</p><ul>{selected.input.criteria.map(item => <li key={item.id}><strong>{item.id}</strong>: {item.description}</li>)}</ul><p className="repository-evaluation-sha">Versión de criterios: <code>{selected.criteria_hash}</code></p></details>{selected.report && <MarkdownReport value={selected.report} />}<EvaluationEvidence evaluationId={selected.id} status={selected.status}/><div className="repository-report-actions">{selected.report && <a className="repository-button secondary" href={download} download={`evaluacion-${selected.id}.md`}>Descargar evaluación .md</a>}{execution && <a className="repository-button secondary" href={logs}>Ver ejecución y logs de evaluación</a>}<a className="repository-button secondary" href={selected.pr.url} target="_blank" rel="noreferrer">Abrir PR evaluada</a></div></article>}
    </>}
  </section>;
}
