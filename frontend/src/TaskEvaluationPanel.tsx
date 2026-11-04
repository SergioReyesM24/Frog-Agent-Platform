import {EvaluationEvidence} from "./EvaluationEvidence";
import {useEffect, useState} from "react";
import {MarkdownReport} from "./MarkdownReport";

type Evaluation = {id: string; status: string; outcome: string | null; error: string | null; report: string | null; input: {head_sha: string; deployment?: {id: string; image_digest: string; expires_at: string} | null}; execution?: {execution_id?: string; runtime_execution_id?: string; status?: string} | null};
type TaskEvaluation = {repository: string; task_status: string; plan: {trigger: string; environment: string | null; task_context: string; criteria: {id: string; description: string}[]; criteria_hash: string} | null; pull_request: {url: string} | null; environments: {id: string; url: string}[]; evaluation: Evaluation | null};
const labels: Record<string,string> = {WAITING_FOR_DEPLOYMENT: "Esperando notificación del CI", WAITING_FOR_ENVIRONMENT: "Esperando al despliegue del cambio", QUEUED: "En cola", RUNNING: "Evaluando", COMPLETED: "Evaluación terminada", FAILED: "No se pudo evaluar", STALE: "Resultado sin vigencia", PASS: "Cumple los criterios", FAIL: "No cumple los criterios", INCONCLUSIVE: "Resultado inconcluso"};

export function TaskEvaluationPanel({executionId}: {executionId: string}) {
  const [task, setTask] = useState<TaskEvaluation | null>(null);
  const [environment, setEnvironment] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const endpoint = `/api/change-evaluations/tasks/${encodeURIComponent(executionId)}`;
  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const response = await fetch(endpoint, {credentials: "same-origin"});
        if (!response.ok) throw new Error(response.status === 401 ? "Inicia sesión como administrador de Frog para consultar la evaluación." : "No se pudo consultar la evaluación de esta tarea.");
        const next: TaskEvaluation = await response.json();
        if (active) {setTask(next); setError(""); setEnvironment(current => current || next.plan?.environment || next.environments?.[0]?.id || "");}
      } catch (reason) {if (active) setError((reason as Error).message);}
    }
    void load(); const timer = window.setInterval(load, 5000);
    return () => {active = false; window.clearInterval(timer);};
  }, [endpoint]);
  async function launch() {
    setBusy(true); setError("");
    try {
      const response = await fetch(`${endpoint}?${new URLSearchParams({environment})}`, {method: "POST", credentials: "same-origin"});
      if (!response.ok) throw new Error("No se pudo iniciar la evaluación. Comprueba la PR y el entorno; puedes reintentar sin duplicarla.");
      const evaluation: Evaluation | null = await response.json();
      if (evaluation) setTask(current => current ? {...current, evaluation} : current);
    } catch (reason) {setError((reason as Error).message);}
    finally {setBusy(false);}
  }
  if (!task?.plan && !error) return null;
  const evaluation = task?.evaluation;
  const runId = evaluation?.execution?.runtime_execution_id || evaluation?.execution?.execution_id;
  return <section className="panel repository-evaluation" aria-label="Evaluación del cambio de esta tarea">
    <h2>Evaluación del cambio</h2>
    {error && <p role="status">{error}</p>}
    {task?.plan && <>
      <p>{task.plan.trigger === "pull_request" ? "Evaluación automática solicitada por la política del repositorio. Frog espera la PR publicada y el despliegue del commit correcto." : "Esta tarea conserva sus criterios originales. Puedes evaluar su PR cuando esté desplegada."}</p>
      {task.pull_request && <p><a className="pr-link" href={task.pull_request.url} target="_blank" rel="noreferrer">Abrir PR de esta tarea ↗</a></p>}
      <details><summary>Objetivo y criterios originales</summary><p>{task.plan.task_context}</p><ul>{task.plan.criteria.map(item => <li key={item.id}><strong>{item.id}</strong>: {item.description}</li>)}</ul></details>
      {!evaluation && (task.task_status !== "SUCCESS" || !task.pull_request ? <p>Esperando a que la tarea termine correctamente y publique su PR.</p> : task.plan.trigger === "pull_request" ? <p role="status">Preparando la evaluación automática. Si no avanza, revisa la configuración del entorno, el agente y el acceso a la PR.</p> : <><label>Entorno para evaluar<select value={environment} onChange={event => setEnvironment(event.target.value)}>{task.environments.map(item => <option key={item.id} value={item.id}>{item.id}</option>)}</select></label><button className="repository-button" disabled={busy || !environment} onClick={() => void launch()}>{busy ? "Guardando…" : "Evaluar esta tarea"}</button></>)}
      {evaluation && <><p role="status">{labels[evaluation.status] || evaluation.status}{evaluation.outcome ? ` · ${labels[evaluation.outcome] || evaluation.outcome}` : ""}</p><p>Commit: <code>{evaluation.input.head_sha}</code></p>{evaluation.input.deployment && <p>Identidad declarada por CI · imagen <code>{evaluation.input.deployment.image_digest}</code> · caduca {new Date(evaluation.input.deployment.expires_at).toLocaleString("es-ES")}</p>}{evaluation.error && <p>{evaluation.error}</p>}{evaluation.report && <MarkdownReport value={evaluation.report} />}<EvaluationEvidence evaluationId={evaluation.id} status={evaluation.status}/>{runId && <a className="pr-link" href={`/runs?${new URLSearchParams({execution_id: runId, source: "repository_action", connection_id: "repositories"})}`}>Ver ejecución y logs de evaluación ↗</a>}</>}
    </>}
  </section>;
}
