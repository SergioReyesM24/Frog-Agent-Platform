import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { ExecutionMap } from "./ExecutionMap";
import { MarkdownReport } from "./MarkdownReport";
import "./runs-views.css";
import { TaskLauncher } from "./TaskLauncher";
import { TaskEvaluationPanel } from "./TaskEvaluationPanel";
import { SearchSelect } from "./SearchControls";
import { ArrowUpRight, LoaderCircle, RefreshCw } from "lucide-react";

type Run = Record<string, any>;
type Workspace = Record<string, any>;
type RunSnapshot = { current: Run[]; recent: Run[] };
type Lane = "queued" | "running" | "completed" | "failed" | "attention";
type DateFilter = "all" | "today" | "yesterday" | "last7" | "range" | "day";
type DateWindow = { start: number; end: number };
const runFiltersStorageKey = "frog-runs-filters";

const activities = {
  all: "Todas",
  prs: "Revisiones de PR",
  tickets: "Tickets",
  native: "Tareas nativas",
  audits: "Análisis",
} as const;
type Activity = keyof typeof activities;
const statusAppearance: Record<string, string> = {
  QUEUED: "queued", PENDING: "queued", WAITING: "queued", RUNNING: "running",
  SUCCESS: "success", RED_CONFIRMED: "success", GREEN_CONFIRMED: "success", FIX_VERIFIED: "success",
  REVIEW_APPROVED: "success", COMMIT_SUCCESS: "success", PUSH_SUCCESS: "success", BUG_COMPLETED: "success",
  PROTECTED_TEST_MODIFIED: "failed", FIX_FAILED: "failed", REGRESSION_FAILED: "failed",
  REVIEWER_MODIFIED_FILES: "failed", NEEDS_CHANGES: "failed", REVIEW_FAILED: "failed", FAILED: "failed",
  NEEDS_EVIDENCE: "needs-evidence", CANCELLED: "cancelled", INTERRUPTED: "cancelled",
};
const lanes: { id: Lane; title: string; description: string }[] = [
  { id: "queued", title: "En espera", description: "Preparadas para empezar" },
  { id: "running", title: "En ejecución", description: "Agentes trabajando ahora" },
  { id: "completed", title: "Completadas", description: "Ejecuciones finalizadas con éxito" },
  { id: "failed", title: "Fallidas", description: "Ejecuciones con errores" },
  { id: "attention", title: "Requieren atención", description: "Pausadas, canceladas o sin evidencias" },
];

function dateLabel(value?: string) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("es-ES", {
    day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  });
}

function cardDateLabel(value?: string) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("es-ES", {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
}

function dateInputValue(date: Date) {
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function localDateStart(value: string) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return null;
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return dateInputValue(date) === value ? date : null;
}

function dateWindow(filter: DateFilter, from: string, to: string, now = new Date()): DateWindow | null {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (filter === "today") return { start: today.getTime(), end: new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1).getTime() };
  if (filter === "yesterday") {
    const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
    return { start: yesterday.getTime(), end: today.getTime() };
  }
  if (filter === "last7") return { start: now.getTime() - 7 * 24 * 60 * 60 * 1000, end: now.getTime() + 1 };
  if (filter === "day") {
    const start = localDateStart(from);
    return start ? { start: start.getTime(), end: new Date(start.getFullYear(), start.getMonth(), start.getDate() + 1).getTime() } : null;
  }
  if (filter === "range") {
    const start = localDateStart(from);
    const lastDay = localDateStart(to);
    if (!start || !lastDay || start > lastDay) return null;
    return { start: start.getTime(), end: new Date(lastDay.getFullYear(), lastDay.getMonth(), lastDay.getDate() + 1).getTime() };
  }
  return null;
}

function isInDateWindow(run: Run, window: DateWindow | null) {
  if (!window) return false;
  const startedAt = Date.parse(run.started_at || run.created_at || "");
  return Number.isFinite(startedAt) && startedAt >= window.start && startedAt < window.end;
}

function elapsed(run: Run) {
  if (!run.started_at) return "—";
  const start = new Date(run.started_at).getTime();
  const end = run.finished_at ? new Date(run.finished_at).getTime() : Date.now();
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return "—";
  const seconds = Math.floor((end - start) / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return [hours && `${hours}h`, (hours || minutes) && `${minutes}m`, `${seconds % 60}s`].filter(Boolean).join(" ");
}

function safeSummary(value?: string) {
  if (!value) return "—";
  return String(value).split(/\r?\n/, 1)[0]
    .replace(/(Bearer\s+|(?:token|password|secret|api[_-]?key)\s*[:=]\s*)\S+/gi, "$1[oculto]")
    .slice(0, 240);
}

function savedRunFilters() {
  try { return new URLSearchParams(window.sessionStorage.getItem(runFiltersStorageKey) || ""); }
  catch { return new URLSearchParams(); }
}

function saveRunFilters(activity: Activity, repository: string, view: string, dateFilter: DateFilter, dateFrom: string, dateTo: string) {
  const saved = new URLSearchParams();
  if (activity !== "all") saved.set("activity", activity);
  if (repository) saved.set("repository", repository);
  if (view !== "individual") saved.set("view", view);
  if (dateFilter !== "all") saved.set("date", dateFilter);
  if (dateFilter === "day" || dateFilter === "range") saved.set("date_from", dateFrom);
  if (dateFilter === "range") saved.set("date_to", dateTo);
  try { window.sessionStorage.setItem(runFiltersStorageKey, saved.toString()); }
  catch { /* The URL still preserves filters when session storage is unavailable. */ }
}

function requestUrl(run: Run, view: string, activity: Activity, repository: string, dateFilter: DateFilter, dateFrom: string, dateTo: string) {
  if (!run.execution_id) {
    const job = run.external_id || run.issue_key || run.work_item_id;
    const jobRepository = runRepository(run) || run.connection_id;
    if (run.source === "repository_action" && job && jobRepository) {
      return `/repositories?${new URLSearchParams({ repository: jobRepository, job })}`;
    }
    return undefined;
  }
  const query = new URLSearchParams();
  const layout = new URLSearchParams(window.location.search).get("layout");
  if (layout) query.set("layout", layout);
  if (run.execution_id) query.set("execution_id", run.execution_id);
  if (run.source) query.set("source", run.source);
  if (run.connection_id) query.set("connection_id", run.connection_id);
  if (activity !== "all") query.set("activity", activity);
  if (repository) query.set("repository", repository);
  if (view !== "individual") query.set("view", view);
  if (dateFilter !== "all") query.set("date", dateFilter);
  if (dateFilter === "day" || dateFilter === "range") query.set("date_from", dateFrom);
  if (dateFilter === "range") query.set("date_to", dateTo);
  return `/runs?${query}`;
}

function executionForWorkspace(workspace: Workspace, snapshot: RunSnapshot) {
  const externalId = workspace.external_id || workspace.issue_key;
  return [...snapshot.current, ...snapshot.recent]
    .filter(run => run.execution_id
      && run.source === workspace.source
      && (run.connection_id || "default") === (workspace.connection_id || "default")
      && (run.external_id || run.issue_key) === externalId)
    .sort((left, right) => (Date.parse(right.started_at || "") || 0) - (Date.parse(left.started_at || "") || 0))[0];
}

function matchesActivity(run: Run, activity: Activity) {
  if (activity === "all") return true;
  if (activity === "native") return run.source === "native_api";
  if (activity === "audits") return run.source === "repository_action";
  return activity === "prs" ? ["github_pr", "bitbucket_pr"].includes(run.source)
    : ["jira", "linear"].includes(run.source);
}

function runRepository(run: Run) { return run.repository_key || run.repository || ""; }
function overallStatus(run: Run) {
  if (run.board_status) return run.board_status;
  const status = run.execution_status;
  return status && !["QUEUED", "RUNNING"].includes(status) ? status : run.status || run.workflow_status || status;
}

function groupExecutions(runs: RunSnapshot): Run[] {
  const groups = new Map<string, { run: Run; active: boolean }[]>();
  const seen = new Set<string>();
  for (const [run, active] of [...runs.current.map(run => [run, true] as const), ...runs.recent.map(run => [run, false] as const)]) {
    const key = run.execution_id || run.workflow_run_id || run.issue_key;
    if (key && seen.has(String(key))) continue;
    if (key) seen.add(String(key));
    const identity = [run.source || "default", run.connection_id || "default", runRepository(run), run.external_id || run.issue_key || run.work_item_id || key].join("\u0000");
    groups.set(identity, [...(groups.get(identity) || []), { run, active }]);
  }
  return [...groups.values()].map(entries => {
    entries.sort((left, right) => (Date.parse(right.run.started_at || "") || 0) - (Date.parse(left.run.started_at || "") || 0));
    const active = entries.filter(entry => entry.active);
    const run = (active[0] || entries[0]).run;
    const status = overallStatus(run);
    const blocked = statusAppearance[status] === "failed" || ["NEEDS_EVIDENCE", "CANCELLED", "INTERRUPTED"].includes(status);
    const boardStatus = active.length ? blocked ? status : run.execution_status === "QUEUED" ? "QUEUED" : "RUNNING" : status;
    return { ...run, board_status: boardStatus, execution_history: entries.map(entry => entry.run), active_execution_count: active.length };
  });
}

function laneFor(run: Run, active: boolean): Lane {
  const status = overallStatus(run);
  if (run.execution_status && !["QUEUED", "RUNNING"].includes(run.execution_status)) {
    if (["NEEDS_EVIDENCE", "CANCELLED", "INTERRUPTED"].includes(status)) return "attention";
    if (statusAppearance[status] === "failed") return "failed";
    if (statusAppearance[status] === "success") return "completed";
  }
  const statuses = [status, run.workflow_status];
  if (statuses.some(value => ["NEEDS_EVIDENCE", "CANCELLED", "INTERRUPTED"].includes(value))) return "attention";
  if (statuses.some(value => statusAppearance[value] === "failed")) return "failed";
  if (active || (!run.finished_at && statuses.includes("RUNNING"))) return [run.status, run.phase].some(value => statusAppearance[value] === "queued") ? "queued" : "running";
  if (status === "SUCCESS" || run.workflow_status === "SUCCESS" || statusAppearance[status] === "success") return "completed";
  return "attention";
}

function Badge({ status }: { status?: string }) {
  return <span className={`badge ${statusAppearance[status || ""] || ""}`}>{status || "—"}</span>;
}

function agentLabel(run: Run) {
  const agents = (run.steps || []).filter((step: Run) => step.type === "agent" && step.backend);
  const agent = agents.find((step: Run) => step.status === "RUNNING") || agents.at(-1);
  return run.current_agent || agent?.backend || "";
}

function agentAvatar(run: Run) {
  const status = overallStatus(run);
  if (statusAppearance[status] === "failed") {
    return { src: "/ui-assets/frog-failed.png", alt: "Ejecución fallida" };
  }

  const steps: Run[] = [
    ...(run.workflow_history || []).flatMap((workflow: Run) => workflow.steps || []),
    ...(run.steps || []),
  ];
  const agentSteps = steps.filter(step => step.type === "agent");
  const workflowLabel = [run.workflow_name, run.workflow_family].filter(Boolean).join(" ").toLowerCase();
  const role = agentSteps.find(step => step.status === "RUNNING")?.role
    || [...agentSteps].reverse().find(step => step.role)?.role
    || (run.execution_kind === "code_review" || /review/.test(workflowLabel) ? "reviewer" : null)
    || (run.execution_kind === "code_fix" || /simple-change|pr-fix/.test(workflowLabel) ? "implementer" : null);

  if (role === "reviewer") return { src: "/ui-assets/frog-reviewer.png", alt: "Agente reviewer" };
  if (role === "implementer") return { src: "/ui-assets/frog-implementer.png", alt: "Agente implementador" };
  return { src: "/ui-assets/frog-agent-mark.png", alt: "Agente" };
}

function RunCard({ run, view, activity, repository, dateFilter, dateFrom, dateTo }: { run: Run; view: string; activity: Activity; repository: string; dateFilter: DateFilter; dateFrom: string; dateTo: string }) {
  const executions: Run[] = run.execution_history || [];
  const title = run.display_name || run.workflow_name || run.title || run.external_id || run.issue_key || "Ejecución";
  const context = [run.repository || runRepository(run), run.external_id || run.issue_key || run.work_item_id].filter(Boolean).join(" · ");
  const activityMeta = [agentLabel(run), cardDateLabel(run.started_at), elapsed(run)].filter(Boolean).join(" · ");
  const avatar = agentAvatar(run);
  const status = overallStatus(run);
  if (executions.length > 1) {
    return <details className="run run-group" key={run.execution_id || run.workflow_run_id}>
      <summary className="run-group-summary">
        <span className="run-card-copy"><strong>{title}</strong>
          {context && <span className="meta card-context">{context}</span>}
          <span className="meta card-activity">{[`${executions.length} ejecuciones`, run.active_execution_count ? `${run.active_execution_count} en curso` : null, cardDateLabel(run.started_at)].filter(Boolean).join(" · ")}</span>
          <span className="card-status"><Badge status={status} /></span>
        </span><img className="run-avatar" src={avatar.src} alt={avatar.alt} />
      </summary>
      <ol className="run-group-executions">{executions.map((execution, index) => {
        const href = requestUrl(execution, view, activity, repository, dateFilter, dateFrom, dateTo);
        return <li key={execution.execution_id || execution.workflow_run_id || index}>
          {href
            ? <a href={href}>{[dateLabel(execution.started_at), elapsed(execution)].filter(Boolean).join(" · ")}</a>
            : <span>{[dateLabel(execution.started_at), elapsed(execution)].filter(Boolean).join(" · ")}</span>}
          <Badge status={overallStatus(execution)} />
        </li>;
      })}</ol>
    </details>;
  }

  const cardStatus = status === "RUNNING" && statusAppearance[run.phase] === "queued" ? run.phase : status;
  const content = <>
    <span className="run-card-copy"><strong>{title}</strong>
      {context && <span className="meta card-context">{context}</span>}
      {activityMeta && <span className="meta card-activity">{activityMeta}</span>}
      <span className="card-status"><Badge status={cardStatus} /></span>
    </span><img className="run-avatar" src={avatar.src} alt={avatar.alt} />
  </>;
  const href = requestUrl(run, view, activity, repository, dateFilter, dateFrom, dateTo);
  return href
    ? <a className="run" href={href}>{content}</a>
    : <div className="run">{content}</div>;
}

function jsonRequest<T>(url: string, init?: RequestInit): Promise<T> {
  return fetch(url, {credentials: "same-origin", ...init}).then(async response => {
    const payload = await response.json();
    if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "No se pudo completar la operación.");
    return payload as T;
  });
}

function RunDetail({ run, activity, repository, view, dateFilter, dateFrom, dateTo, onRefresh }: { run: Run; activity: Activity; repository: string; view: string; dateFilter: DateFilter; dateFrom: string; dateTo: string; onRefresh: () => void }) {
  const [message, setMessage] = useState("");
  const [logsRequested, setLogsRequested] = useState(false);
  const [logs, setLogs] = useState<Run[]>([]);
  const [logsLoading, setLogsLoading] = useState(false);
  const runId = run.execution_id;
  const result = [...(run.reports || [])].reverse().find(entry => ["completed", "failed", "bug_completed", "investigation"].includes(entry.payload?.operation))?.payload;
  const resultText = result?.report || result?.details || result?.review_summary || "";
  const id = run.external_id || run.issue_key;
  const detailQuery = new URLSearchParams();
  if (activity !== "all") detailQuery.set("activity", activity);
  if (repository) detailQuery.set("repository", repository);
  if (run.source) detailQuery.set("source", run.source);
  if (run.connection_id) detailQuery.set("connection_id", run.connection_id);
  const backQuery = new URLSearchParams();
  const layout = new URLSearchParams(window.location.search).get("layout");
  if (layout) backQuery.set("layout", layout);
  if (activity !== "all") backQuery.set("activity", activity);
  if (repository) backQuery.set("repository", repository);
  if (view === "grouped") backQuery.set("view", "grouped");
  if (dateFilter !== "all") backQuery.set("date", dateFilter);
  if (dateFilter === "day" || dateFilter === "range") backQuery.set("date_from", dateFrom);
  if (dateFilter === "range") backQuery.set("date_to", dateTo);

  useEffect(() => { setLogs([]); setLogsRequested(false); }, [runId]);
  useEffect(() => {
    if (!logsRequested || !runId) return;
    let cancelled = false;
    const load = async () => {
      setLogsLoading(true);
      try {
        const result = await jsonRequest<{ execution_id: string; steps: Run[] }>(`/api/executions/${encodeURIComponent(runId)}/logs`);
        if (!cancelled && result.execution_id === runId) setLogs(result.steps || []);
      } catch (error) { if (!cancelled) setMessage((error as Error).message || "No se pudieron cargar los logs."); }
      finally { if (!cancelled) setLogsLoading(false); }
    };
    void load();
    const timer = window.setInterval(load, ["QUEUED", "RUNNING"].includes(run.execution_status) ? 1500 : 15000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [logsRequested, runId, run.execution_status]);

  async function workspaceAction(action: string, successMessage: string, discard = false) {
    const query = new URLSearchParams({ source: run.source || "default", connection_id: run.connection_id || "default" });
    if (discard) query.set("discard_changes", "true");
    try {
      await jsonRequest(`/api/workspaces/${encodeURIComponent(id)}/${action}?${query}`, { method: "POST", headers: { "X-Requested-With": "XMLHttpRequest" } });
      setMessage(successMessage);
      onRefresh();
    } catch (error) {
      const detail = (error as Error & { detail?: any }).detail;
      if (action === "delete" && !discard && detail?.code === "UNCOMMITTED_CHANGES") {
        const files = Array.isArray(detail.changed_files) ? detail.changed_files : [];
        const warning = ["Estos cambios locales se perderán:", "", ...(files.length ? files.map((path: string) => `• ${path}`) : ["(sin lista de archivos)"]), "", "Se eliminará todo el workspace, incluidos archivos ignorados. La rama Git se conservará.", "¿Descartar los cambios y continuar?"].join("\n");
        if (window.confirm(warning)) return workspaceAction(action, successMessage, true);
        setMessage("Borrado cancelado; se conservaron el workspace y sus cambios.");
        return;
      }
      setMessage((error as Error).message || "No se pudo completar la acción.");
    }
  }

  const fields: [string, any][] = [
    ["Work Item", id], ["Execution", run.execution_status], ["Validation", run.validation_status], ["Publication", run.publication_status],
    ["Runtime", run.runtime_backend], ["Runtime ID", run.runtime_id], ["Pull request", run.pull_request?.url], ["Base SHA", run.base_commit_sha],
    ["Source", run.source || "default"], ["Workflow", run.workflow_name], ["Estado workflow", run.workflow_status], ["Gate de Bug", run.gate_status],
    ["Paso actual", run.current_step], ["Fase", run.phase], ["Repositorio", run.repository], ["Rama base", run.base_branch], ["Rama", run.branch],
    ["Workspace", run.workspace], ["Agente actual", run.current_agent], ["Inicio", dateLabel(run.started_at)], ["Fin", dateLabel(run.finished_at)],
    ["Duración", elapsed(run)], ["Pruebas", run.tests_status], ["Commit", run.commit_sha], ["Push", run.push_status],
  ];
  const steps: Run[] = (run.workflows || []).flatMap((workflow: Run) => (workflow.steps || []).map((step: Run) => ({ ...step, workflow_name: workflow.workflow_name })));
  if (!steps.length) steps.push(...(run.steps || []));
  const retention = run.workspace_retention;
  const activeAgent = (run.available_actions || []).includes("cancel");
  const externalUrl = (() => { try { const url = new URL(run.external_url); return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : undefined; } catch { return undefined; } })();
  const events = (run.events || []).filter((event: Run) => event.timestamp || event.created_at);

  return <>
    <a className="back" href={`/runs${backQuery.size ? `?${backQuery}` : ""}`}>← Volver a ejecuciones</a>
    <div className="detail-head"><h2>{run.display_name || run.workflow_name || run.title || id || "Detalle"}</h2><Badge status={overallStatus(run)} />
      {run.agent_session_id && run.runtime_backend !== "local" && <a className="pr-link" href={`/runs?session_id=${encodeURIComponent(run.agent_session_id)}`}>Continue conversation ↗</a>}
      {externalUrl && <a className="pr-link" href={externalUrl} target="_blank" rel="noopener noreferrer">{run.external_link_label || "Ver tarea"}</a>}
      {activeAgent && <button className="cancel-button" type="button" disabled={run.cancellation_requested} onClick={async () => {
        try { await jsonRequest(`/api/executions/${encodeURIComponent(runId)}/cancel`, { method: "POST", headers: { "X-Requested-With": "XMLHttpRequest" } }); setMessage("Cancelación solicitada."); onRefresh(); }
        catch (error) { setMessage((error as Error).message || "No se pudo solicitar la cancelación."); }
      }}>{run.cancellation_requested ? "Cancelando…" : "Cancelar agente"}</button>}
    </div>
    {run.source === "repository_action" && <a className="pr-link" href={`/repositories?${new URLSearchParams({ repository: run.repository, job: id })}`}>Ver informe y acciones del repositorio ↗</a>}
    {message && <p className="muted detail-message" role="status" aria-live="polite">{message}</p>}
    <section className="panel run-overview"><dl>{[["Repositorio", run.repository], ["Agente", agentLabel(run)], ["Inicio", run.started_at ? dateLabel(run.started_at) : null], ["Duración", run.started_at ? elapsed(run) : null], ["Rama", run.branch || run.base_branch]].filter(([, value]) => value).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl></section>
    {resultText && <section className="panel"><h2>Resultado de la tarea</h2><MarkdownReport value={resultText} /><a className="repository-button secondary" href={`data:text/markdown;charset=utf-8,${encodeURIComponent(resultText)}`} download={`task-${runId}.md`}>Descargar resultado .md</a></section>}
    <details className="panel run-technical"><summary>Detalles técnicos y pasos</summary>
      <dl>{fields.filter(([, value]) => value && value !== "—").map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value || "—"}</dd></div>)}</dl>
      <div className="stages" aria-label="Pasos del workflow">{(steps.length ? steps.map(step => [
        `${step.workflow_name ? `${step.workflow_name} · ` : ""}${step.id || step.step_id} (${step.type || step.step_type})`,
        [step.status, step.backend, step.exit_code == null ? null : `exit ${step.exit_code}`, step.duration == null ? elapsed(step) : `${Math.floor(step.duration)}s`].filter(Boolean).join(" · "),
      ]) : [["Agente", run.current_agent], ["Tests", run.tests_status]]).concat([["Commit", run.commit_sha ? "Registrado" : null], ["Push", run.push_status]]).map(([label, value], index) => <div className="stage" key={`${label}-${index}`}><span>{label}</span><strong>{value || "—"}</strong></div>)}</div>
    </details>
    {(run.error || run.error_detail) && <section className="panel error">{[run.error ? safeSummary(run.error) : null, run.error_detail].filter(Boolean).join("\n")}</section>}
    {run.source === "native_api" && runId && <TaskEvaluationPanel key={runId} executionId={runId} />}
    {retention && <section className="panel">
      <div className="section-heading"><h2>Workspace retenido</h2><span className="meta">{retention.pinned ? "Fijado; no se eliminará automáticamente" : retention.active ? "Hay una terminal abierta; la limpieza esperará" : `Se eliminará en ${Math.ceil(retention.seconds_remaining / 3600)} h`}</span></div>
      <p className="muted">Último uso: {dateLabel(retention.last_used_at)}</p>
      <div className="workspace-actions">{Object.entries(retention.sessions || {}).filter(([, session]: any) => session.available).map(([backend, session]: any) => <button key={backend} className="workspace-button primary" disabled={retention.active} onClick={() => workspaceAction(`sessions/${encodeURIComponent(backend)}/open`, `Terminal de ${session.display_name || backend} abierta.`)}>{session.active ? `${session.display_name || backend} abierto` : `Continuar con ${session.display_name || backend}`}</button>)}
        <button className="workspace-button" onClick={() => workspaceAction(retention.pinned ? "unpin" : "pin", retention.pinned ? "Workspace liberado; vuelve a contar el plazo de retención." : "Workspace fijado; no se eliminará automáticamente.")}>{retention.pinned ? "Liberar workspace" : "Mantener workspace"}</button>
        <button className="workspace-button danger" disabled={retention.active} onClick={() => { if (window.confirm("¿Eliminar todo el workspace retenido? La rama Git se conservará. Si hay cambios locales, se mostrará la lista para confirmar su descarte.")) void workspaceAction("delete", "Workspace eliminado."); }}>Eliminar ahora</button>
      </div>
    </section>}
    {!!run.changed_files?.length && <section className="panel"><h2>Archivos modificados</h2><ul className="files">{run.changed_files.map((path: string) => <li key={path}>{path}</li>)}</ul></section>}
    {!!events.length && <details className="panel run-technical"><summary>Actividad del workflow</summary><ol className="timeline">{events.map((event: Run, index: number) => <li key={`${event.timestamp || event.created_at}-${index}`}><time>{dateLabel(event.timestamp || event.created_at)}</time><span>{safeSummary(event.message)}</span></li>)}</ol></details>}
    {runId && <section className="panel"><div className="section-heading"><h2>Logs de ejecución</h2><button className="logs-button" type="button" disabled={logsLoading} onClick={() => setLogsRequested(value => !value)}>{logsLoading ? "Cargando…" : logsRequested ? "Ocultar logs" : "Mostrar logs"}</button></div>
      <p className="muted">Muestra la ejecución completa y se actualiza automáticamente mientras sigue activa.</p>
      {logsRequested && <div className="logs-list">{logs.length ? logs.map(step => <details className="log-step" key={`${step.workflow_run_id || ""}:${step.step_id}:${step.attempt}`} open={step.status === "RUNNING" || logs.length === 1}><summary>{[step.step_id, step.backend, step.status].filter(Boolean).join(" · ")}</summary>
        <div className="log-stream"><pre className="log-output" tabIndex={0} aria-label="Actividad del agente">{step.stdout || "Sin actividad capturada."}</pre></div>{step.stderr && <details className="log-stream"><summary>Diagnóstico del proceso</summary><pre className="log-output" tabIndex={0}>{step.stderr}</pre></details>}</details>) : <p className="muted">Todavía no hay pasos con logs guardados.</p>}</div>}
    </section>}
  </>;
}

function RunsPage() {
  const params = new URLSearchParams(window.location.search);
  const storedFilters = savedRunFilters();
  const filterValue = (key: string) => params.has(key) ? params.get(key) || "" : storedFilters.get(key) || "";
  const [executionId, setExecutionId] = useState(params.get("execution_id"));
  const [layout, setLayout] = useState(() => ["list", "kanban"].includes(params.get("layout") || "") ? params.get("layout")! : "map");
  const [catalogRepositories, setCatalogRepositories] = useState<string[]>([]);
  const drawer = useRef<HTMLElement>(null);
  const [nativeAccess, setNativeAccess] = useState(false);
  const [nativeMessage, setNativeMessage] = useState("");
  const [activity, setActivity] = useState<Activity>(() => Object.prototype.hasOwnProperty.call(activities, filterValue("activity")) ? filterValue("activity") as Activity : "all");
  const [repository, setRepository] = useState(filterValue("repository"));
  const [view, setView] = useState(filterValue("view") === "grouped" ? "grouped" : "individual");
  const [dateFilter, setDateFilter] = useState<DateFilter>(() => {
    const value = filterValue("date");
    return ["all", "today", "yesterday", "last7", "range", "day"].includes(value || "") ? value as DateFilter : "all";
  });
  const [dateFrom, setDateFrom] = useState(() => filterValue("date_from") || dateInputValue(new Date()));
  const [dateTo, setDateTo] = useState(() => filterValue("date_to") || dateInputValue(new Date()));
  const [snapshot, setSnapshot] = useState<RunSnapshot>({ current: [], recent: [] });
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [health, setHealth] = useState("Conectando…");
  const [detail, setDetail] = useState<Run | null>(null);
  const [detailMessage, setDetailMessage] = useState("Cargando…");
  const [updated, setUpdated] = useState("—");
  const [refreshVersion, setRefreshVersion] = useState(0);

  function openExecution(event: MouseEvent<HTMLElement>) {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const anchor = (event.target as Element).closest<HTMLAnchorElement>("a[href]");
    if (!anchor || anchor.origin !== window.location.origin || anchor.pathname !== "/runs") return;
    // Conversation routing belongs to PlatformApp, outside this execution detail view.
    if (new URL(anchor.href).searchParams.has("session_id")) return;
    event.preventDefault(); window.history.pushState(null, "", anchor.href);
    setExecutionId(new URL(anchor.href).searchParams.get("execution_id")); setDetail(null);
  }
  useEffect(() => {
    const back = () => {const query = new URLSearchParams(window.location.search); setExecutionId(query.get("execution_id")); setLayout(["list", "kanban"].includes(query.get("layout") || "") ? query.get("layout")! : "map"); setDetail(null);};
    window.addEventListener("popstate", back); return () => window.removeEventListener("popstate", back);
  }, []);
  function closeDetail() {
    const url = new URL(window.location.href);
    url.searchParams.delete("execution_id");
    window.history.pushState(null, "", url);
    setExecutionId(null); setDetail(null);
  }
  useEffect(() => {
    if (!executionId) return;
    const outside = (event: PointerEvent) => {if (drawer.current && !drawer.current.contains(event.target as Node)) closeDetail();};
    const escape = (event: KeyboardEvent) => {if (event.key === "Escape") closeDetail();};
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {document.removeEventListener("pointerdown", outside); document.removeEventListener("keydown", escape);};
  }, [executionId]);
  useEffect(() => {
    let stopped = false;
    void jsonRequest<{repositories?: {name: string}[]}>("/api/repository-actions").then(result => {
      if (!stopped) setCatalogRepositories((result.repositories || []).map(repository => repository.name));
    }).catch(() => {});
    return () => {stopped = true;};
  }, []);
  function changeLayout(next: string) {
    setLayout(next);
    const url = new URL(window.location.href); url.searchParams.set("layout", next);
    window.history.replaceState(null, "", url);
  }
  const launcher = <TaskLauncher onAccessChange={setNativeAccess} onCreated={() => setRefreshVersion(version => version + 1)} />;

  function updateUrl(nextActivity = activity, nextRepository = repository, nextView = view, nextDateFilter = dateFilter, nextDateFrom = dateFrom, nextDateTo = dateTo) {
    const url = new URL(window.location.href);
    for (const [key, value] of [["activity", nextActivity === "all" ? "" : nextActivity], ["repository", nextRepository], ["view", nextView === "individual" ? "" : nextView]]) {
      if (value) url.searchParams.set(key, value); else url.searchParams.delete(key);
    }
    if (nextDateFilter === "all") url.searchParams.delete("date");
    else url.searchParams.set("date", nextDateFilter);
    if (nextDateFilter === "day" || nextDateFilter === "range") url.searchParams.set("date_from", nextDateFrom);
    else url.searchParams.delete("date_from");
    if (nextDateFilter === "range") url.searchParams.set("date_to", nextDateTo);
    else url.searchParams.delete("date_to");
    window.history.replaceState(null, "", url);
    saveRunFilters(nextActivity, nextRepository, nextView, nextDateFilter, nextDateFrom, nextDateTo);
  }

  useEffect(() => saveRunFilters(activity, repository, view, dateFilter, dateFrom, dateTo), [activity, repository, view, dateFilter, dateFrom, dateTo]);

  const selectedDateWindow = dateWindow(dateFilter, dateFrom, dateTo);
  const dateFilterIncomplete = dateFilter !== "all" && selectedDateWindow === null;
  const filtered = useMemo(() => ({
    current: snapshot.current.filter(run => matchesActivity(run, activity) && (!repository || runRepository(run) === repository) && (dateFilter === "all" || isInDateWindow(run, selectedDateWindow))),
    recent: snapshot.recent.filter(run => matchesActivity(run, activity) && (!repository || runRepository(run) === repository) && (dateFilter === "all" || isInDateWindow(run, selectedDateWindow))),
  }), [snapshot, activity, repository, dateFilter, selectedDateWindow]);
  const grouped = useMemo(() => view === "grouped" ? groupExecutions(filtered) : null, [filtered, view]);
  const boardRuns = grouped ? { current: grouped.filter(run => run.active_execution_count), recent: grouped.filter(run => !run.active_execution_count) } : filtered;
  const laneEntries = useMemo(() => {
    const output: Record<Lane, Run[]> = { queued: [], running: [], completed: [], failed: [], attention: [] };
    for (const run of boardRuns.current) output[laneFor(run, true)].push(run);
    for (const run of boardRuns.recent) output[laneFor(run, false)].push(run);
    return output;
  }, [boardRuns]);
  const repositoryNames = [...new Set([...snapshot.current, ...snapshot.recent].map(runRepository).filter(Boolean))].sort() as string[];
  if (repository && !repositoryNames.includes(repository)) repositoryNames.push(repository);
  const detailBackRefresh = () => setRefreshVersion(version => version + 1);

  useEffect(() => {
    let stopped = false;
    let timer = 0;
    const refresh = async () => {
      try {
        const [healthResult, runResult, workspaceResult] = await Promise.all([
          jsonRequest<{ status: string }>("/api/health"), jsonRequest<RunSnapshot>("/api/runs"), jsonRequest<Workspace[]>("/api/workspaces"),
        ]);
        if (nativeAccess) {
          try {
            const native = await jsonRequest<RunSnapshot>("/api/tasks");
            for (const group of ["current", "recent"] as const) runResult[group].push(...native[group].map(run => ({...run, started_at: run.started_at || run.created_at})));
            if (!stopped) setNativeMessage("");
          } catch { if (!stopped) setNativeMessage("No se pudieron actualizar las tareas nativas. Comprueba tu sesión de Frog."); }
        }
        let detailResult: Run | null = null;
        if (executionId) detailResult = await jsonRequest<Run>(`/api/executions/${encodeURIComponent(executionId)}`);
        if (stopped) return;
        setHealth(healthResult.status === "ok" ? "Servicio activo" : "Servicio detenido");
        setSnapshot(runResult);
        setWorkspaces(workspaceResult);
        setUpdated(new Date().toLocaleTimeString("es-ES"));
        if (executionId) { setDetail(detailResult); setDetailMessage(""); }
      } catch {
        if (!stopped) { setHealth("Sin conexión"); setDetail(null); if (executionId) setDetailMessage("No se puede actualizar el detalle."); }
      } finally { if (!stopped) timer = window.setTimeout(refresh, 1500); }
    };
    void refresh();
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [executionId, refreshVersion, nativeAccess]);

  const currentCount = filtered.current.length;
  const recentCount = filtered.recent.length;
  const workspacesFiltered = workspaces.filter(workspace => matchesActivity(workspace, activity) && (!repository || runRepository(workspace) === repository));
  const boardCount = grouped ? grouped.length : currentCount + recentCount;
  const laneRunItems = (lane: Lane) => laneEntries[lane].length ? laneEntries[lane].map((run, index) => <RunCard key={run.execution_id || run.workflow_run_id || `${run.issue_key}-${index}`} run={run} view={view} activity={activity} repository={repository} dateFilter={dateFilter} dateFrom={dateFrom} dateTo={dateTo} />) : <p className="empty">Sin ejecuciones en este estado</p>;

  return <main className="shell" onClick={openExecution}>
    {executionId && <aside className="run-drawer" role="dialog" aria-label="Detalle de ejecución" ref={drawer}>
      <button type="button" className="run-drawer-close" onClick={closeDetail} aria-label="Cerrar detalle">×</button>
      <h2>Detalle de ejecución</h2>
      {detail ? <RunDetail key={executionId} run={detail} activity={activity} repository={repository} view={view} dateFilter={dateFilter} dateFrom={dateFrom} dateTo={dateTo} onRefresh={detailBackRefresh} /> : <p className="muted" role="status">{detailMessage}</p>}
    </aside>}
    <div className="compact-heading"><h1 className="eyebrow">WORKSPACE / EJECUCIONES</h1><span className={`connection ${health === "Servicio activo" ? "online" : "offline"}`}><span className="dot" />{health}</span></div>
    {launcher}{nativeMessage && <p role="status">{nativeMessage}</p>}
    <div className="activity-toolbar">
      <SearchSelect label="Tipo de trabajo" value={activity} onChange={next => { setActivity(next as Activity); updateUrl(next as Activity); }} options={Object.entries(activities).map(([value, label]) => ({value, label}))} />
      <SearchSelect label="Repositorio" value={repository} onChange={next => { setRepository(next); updateUrl(activity, next); }} options={[{value: "", label: "Todos los repositorios"}, ...repositoryNames.map(name => ({value: name, label: name}))]} />
      <SearchSelect label="Fecha" value={dateFilter} onChange={next => { setDateFilter(next as DateFilter); updateUrl(activity, repository, view, next as DateFilter); }} options={[
        {value: "all", label: "Todas las fechas"}, {value: "today", label: "Hoy"}, {value: "yesterday", label: "Ayer"}, {value: "last7", label: "Últimos 7 días"}, {value: "day", label: "Día concreto"}, {value: "range", label: "Rango de fechas"},
      ]} />
      <SearchSelect label="Agrupar por" value={view} onChange={next => { setView(next); updateUrl(activity, repository, next); }} options={[{value: "individual", label: "Sin agrupar"}, {value: "grouped", label: "Ticket o PR"}]} />
      {dateFilter === "day" && <label className="date-board-filter">Día <input type="date" value={dateFrom} onChange={event => { setDateFrom(event.target.value); updateUrl(activity, repository, view, dateFilter, event.target.value, dateTo); }} /></label>}
      {dateFilter === "range" && <div className="date-range-fields"><label>Desde <input type="date" value={dateFrom} onChange={event => { setDateFrom(event.target.value); updateUrl(activity, repository, view, dateFilter, event.target.value, dateTo); }} /></label><label>Hasta <input type="date" value={dateTo} onChange={event => { setDateTo(event.target.value); updateUrl(activity, repository, view, dateFilter, dateFrom, event.target.value); }} /></label></div>}
      {dateFilterIncomplete && <p className="meta date-filter-note" role="status">{dateFilter === "range" ? "Elige un rango válido: la fecha final debe ser igual o posterior a la inicial." : "Elige una fecha válida para filtrar."}</p>}
    </div>
    <dl className="execution-summary" aria-label="Resumen de ejecuciones"><div><dt>En curso</dt><dd>{currentCount}</dd></div><div><dt>Recientes</dt><dd>{recentCount}</dd></div><div><dt>Última actualización</dt><dd>{updated}</dd></div></dl>
    <section aria-labelledby="board-title"><div className="section-heading board-heading"><div><h2 id="board-title">Tablero de agentes</h2><p className="meta">El estado de cada ejecución, de un vistazo.</p></div><span className="meta" role="status">{boardCount}{view === "grouped" ? (boardCount === 1 ? " elemento agrupado" : " elementos agrupados") : (boardCount === 1 ? " ejecución" : " ejecuciones")} · Historial reciente: hasta 20</span></div>
      <div className="run-layout-switch" role="group" aria-label="Vista de ejecuciones">{[["map", "Mapa"], ["list", "Lista"], ["kanban", "Kanban"]].map(([value,label]) => <button type="button" key={value} aria-pressed={layout === value} onClick={() => changeLayout(value)}>{label}</button>)}</div>
      {layout === "map" ? <ExecutionMap runs={[...boardRuns.current, ...boardRuns.recent]} repositories={repository ? [repository] : catalogRepositories} href={run => requestUrl(run, view, activity, repository, dateFilter, dateFrom, dateTo)} />
        : layout === "list" ? <div className="run-list">{[...new Set([...boardRuns.current, ...boardRuns.recent].map(run => runRepository(run) || "Sin repositorio"))].sort().map(name => <section className="run-list-repository" key={name}><h3>{name}</h3><div className="runs">{[...boardRuns.current, ...boardRuns.recent].filter(run => (runRepository(run) || "Sin repositorio") === name).map((run, index) => <RunCard key={run.execution_id || `${run.workflow_run_id}-${index}`} run={run} view={view} activity={activity} repository={repository} dateFilter={dateFilter} dateFrom={dateFrom} dateTo={dateTo} />)}</div></section>)}</div>
        : <div className="kanban-board" tabIndex={0} role="region" aria-label="Tablero de ejecuciones por estado; desplázate para ver todas las columnas">{lanes.map(lane => <section className="kanban-column" data-lane={lane.id} key={lane.id}><div className="kanban-heading"><h3><span className="lane-dot" />{lane.title}</h3><span className="lane-count">{laneEntries[lane.id].length}</span></div><p className="kanban-description">{lane.description}</p><div className="runs" role="region" aria-label={`Tarjetas: ${lane.title}`} tabIndex={0}>{laneRunItems(lane.id)}</div></section>)}</div>}
    </section>
    {!!workspacesFiltered.length && <section aria-labelledby="retained-title"><div className="section-heading"><h2 id="retained-title">Workspaces retenidos</h2><span className="meta">Sesiones que puedes reanudar</span></div><div className="runs">{workspacesFiltered.map(workspace => {
      const execution = executionForWorkspace(workspace, snapshot);
      const key = `${workspace.source}-${workspace.connection_id}-${workspace.external_id}`;
      const content = <><span><strong>{workspace.external_id || workspace.issue_key}</strong><span className="meta">{[workspace.repository, workspace.branch, workspace.pinned ? "Fijado" : `Caduca en ${Math.ceil(workspace.seconds_remaining / 3600)} h`].join(" · ")}</span></span><Badge status={workspace.pinned ? "PINNED" : workspace.outcome?.toUpperCase()} /></>;
      return execution
        ? <a className="run" key={key} href={requestUrl(execution, view, activity, repository, dateFilter, dateFrom, dateTo)}>{content}</a>
        : <div className="run" key={key}>{content}</div>;
    })}</div></section>}
  </main>;
}

export { RunsPage };
