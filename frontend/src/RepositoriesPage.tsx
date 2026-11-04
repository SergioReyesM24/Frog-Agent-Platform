import { AnalysisTypeEditor, type AnalysisDefinition } from "./AnalysisTypeEditor";
import { MarkdownReport } from "./MarkdownReport";
import { RepositoryEvaluationSettings } from "./RepositoryEvaluationSettings";
import { ChangeEvaluationPanel } from "./ChangeEvaluationPanel";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowUpRight, RefreshCw } from "lucide-react";
import { SearchSelect } from "./SearchControls";

type Template = { id: string; title: string; prompt: string; agent: string; timeout_minutes: number; custom?: boolean; overridden?: boolean };
type Repository = { name: string; display_name?: string; base_branch: string; can_create_pr: boolean; publication_error?: string; actions: Template[] };
type Catalog = { available: boolean; reason?: string; repositories: Repository[]; templates: Template[]; agents: string[] };
type Job = { id: string; repository: string; action: string; title: string; status: string; created_at: string; agent: string; error?: string; report?: string; base_branch: string; base_sha?: string; pr_url?: string; workflow_run_id?: number; execution_id?: string; [key: string]: any };

const descriptions: Record<string, string> = {
  "code-review": "Revisa la calidad, seguridad y mantenibilidad de todo el repositorio.",
  "bug-search": "Busca defectos y casos límite, con evidencias y posibles correcciones.",
  "dead-code": "Busca código sin uso y reúne pruebas antes de proponer su eliminación.",
  "stale-experiments": "Audita flags y experimentos obsoletos, incluidas sus dependencias y salvaguardas.",
  "flaky-tests": "Investiga tests inestables a partir del historial CI disponible y sus causas.",
  "ci-optimization": "Propone mejoras de CI con impacto medible en tiempo y recursos.",
};

async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`/api/repository-actions${path}`, {
    method, headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 204 && response.ok) return undefined as T;
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "No se pudo completar la operación.");
  return data as T;
}

function monitorLink(job: Job) {
  const query = new URLSearchParams();
  const executionId = job.runtime_execution_id || job.execution_id;
  if (executionId) query.set("execution_id", executionId);
  else { query.set("issue", job.id); if (job.workflow_run_id != null) query.set("run_id", String(job.workflow_run_id)); }
  query.set("source", "repository_action"); query.set("connection_id", job.repository); query.set("repository", job.repository);
  return `/runs?${query}`;
}

function RepositoryPage() {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [repositoryName, setRepositoryName] = useState("");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [jobMessage, setJobMessage] = useState("Cargando historial…");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [editingType, setEditingType] = useState<AnalysisDefinition | null>(null);
  const [confirmTypeDeletion, setConfirmTypeDeletion] = useState(false);
  function openTypeEditor(type: AnalysisDefinition, deleting = false) {
    setConfirmTypeDeletion(deleting);
    setEditingType(type);
  }
  const [branches, setBranches] = useState<{name: string; sha: string}[]>([]);
  const [branch, setBranch] = useState("");
  const [branchLoading, setBranchLoading] = useState(false);
  const [branchError, setBranchError] = useState("");
  const [branchRefresh, setBranchRefresh] = useState(0);
  const branchRepository = useRef("");
  useEffect(() => {
    let active = true;
    const preferredBranch = branchRepository.current === repositoryName ? branch : "";
    branchRepository.current = repositoryName;
    setBranches([]); setBranch(""); setBranchError("");
    if (!repositoryName) return;
    setBranchLoading(true);
    api<{name: string; sha: string}[]>(`/branches?${new URLSearchParams({repository: repositoryName})}`).then(value => {
      if (!active) return;
      if (!Array.isArray(value)) throw new Error("No se pudieron cargar las ramas de este repositorio.");
      setBranches(value);
      setBranch(value.some(item => item.name === preferredBranch) ? preferredBranch : value.find(item => item.name === catalog?.repositories.find(repo => repo.name === repositoryName)?.base_branch)?.name || value[0]?.name || "");
    }).catch(reason => {if (active) setBranchError(reason.message);}).finally(() => {if (active) setBranchLoading(false);});
    return () => {active = false;};
  }, [repositoryName, branchRefresh]);
  const [selectedReport, setSelectedReport] = useState<Job | null>(null);
  const [evaluationPr, setEvaluationPr] = useState<string | null>(null);
  const [reportMessage, setReportMessage] = useState("");
  const [correcting, setCorrecting] = useState(false);
  const [downloadUrl, setDownloadUrl] = useState("");
  const reportDialog = useRef<HTMLDialogElement>(null);
  const query = useMemo(() => new URLSearchParams(window.location.search), []);
  const initialReportId = useRef(query.get("job"));
  const repository = catalog?.repositories.find(item => item.name === repositoryName);

  const loadCatalog = useCallback(async (preferred?: string) => {
    const value = await api<Catalog>("");
    setCatalog(value);
    const name = preferred || repositoryName || query.get("repository") || value.repositories[0]?.name || "";
    const selected = value.repositories.some(item => item.name === name) ? name : value.repositories[0]?.name || "";
    setRepositoryName(selected);
    return { value, selected };
  }, [query, repositoryName]);

  const loadJobs = useCallback(async (name: string) => {
    if (!name) { setJobs([]); setJobMessage(""); return; }
    try {
      const result = await api<Job[]>(`/runs?${new URLSearchParams({ repository: name })}`);
      setJobs(previous => JSON.stringify(previous) === JSON.stringify(result) ? previous : result);
      setJobMessage(result.length ? "" : "Todavía no hay análisis. Ejecuta una acción para generar el primer informe.");
      setError("");
    } catch (reason) { setError((reason as Error).message); setJobMessage(""); }
  }, []);

  useEffect(() => {
    let active = true;
    api<Catalog>("").then(value => {
      if (!active) return;
      setCatalog(value);
      const requested = query.get("repository");
      setRepositoryName(value.repositories.some(item => item.name === requested) ? requested! : value.repositories[0]?.name || "");
    }).catch(reason => { if (active) setError((reason as Error).message); });
    return () => { active = false; };
  }, [query]);

  useEffect(() => {
    if (!catalog || !initialReportId.current) return;
    const jobId = initialReportId.current;
    initialReportId.current = null;
    void openReport(jobId);
  }, [catalog]);

  useEffect(() => {
    if (!repositoryName) return;
    void loadJobs(repositoryName);
    const timer = window.setInterval(() => void loadJobs(repositoryName), 2000);
    return () => window.clearInterval(timer);
  }, [repositoryName, loadJobs]);

  useEffect(() => {
    if (!selectedReport || !["QUEUED", "RUNNING"].includes(selectedReport.status)) return;
    let active = true;
    const refresh = async () => {
      try {
        const updated = await api<Job>(`/runs/${encodeURIComponent(selectedReport.id)}`);
        if (active) setSelectedReport(previous => previous?.id === updated.id ? updated : previous);
      } catch (reason) {
        if (active) setReportMessage((reason as Error).message);
      }
    };
    const timer = window.setInterval(() => void refresh(), 2000);
    return () => { active = false; window.clearInterval(timer); };
  }, [selectedReport?.id, selectedReport?.status]);

  useEffect(() => {
    if (!selectedReport) { if (reportDialog.current?.open) reportDialog.current.close(); return; }
    if (!reportDialog.current?.open) reportDialog.current?.showModal();
  }, [selectedReport]);

  useEffect(() => {
    if (!selectedReport) { setDownloadUrl(""); return; }
    const url = URL.createObjectURL(new Blob([selectedReport.report || selectedReport.error || "Informe pendiente"], { type: "text/markdown;charset=utf-8" }));
    setDownloadUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [selectedReport]);

  async function selectRepository(name: string) {
    setRepositoryName(name);
    const url = new URL(window.location.href);
    url.searchParams.set("repository", name); url.searchParams.delete("job");
    window.history.replaceState(null, "", url);
  }

  async function launch(action: string) {
    if (!branch || branchLoading) return;
    setSaving(true); setError("");
    try {
      await api<Job>("/runs", "POST", { repository: repositoryName, action, branch });
      setMessage("Análisis encolado. Puedes seguirlo en el Kanban o en el historial.");
      await loadJobs(repositoryName);
    } catch (reason) { setError((reason as Error).message); }
    finally { setSaving(false); }
  }

  async function openReport(id: string) {
    setReportMessage("");
    try { setSelectedReport(await api<Job>(`/runs/${encodeURIComponent(id)}`)); }
    catch (reason) { setReportMessage((reason as Error).message); }
  }

  function closeReport() {
    setSelectedReport(null);
    const url = new URL(window.location.href);
    if (url.searchParams.has("job")) {
      url.searchParams.delete("job");
      window.history.replaceState(null, "", url);
    }
  }

  async function enqueueCorrections() {
    if (!selectedReport) return;
    setCorrecting(true);
    try {
      const job = await api<Job>(`/runs/${encodeURIComponent(selectedReport.id)}/corrections`, "POST", {});
      await loadJobs(repositoryName);
      await openReport(job.id);
    } catch (reason) { setReportMessage((reason as Error).message); }
    finally { setCorrecting(false); }
  }

  return <main className="repository-page">
    <div className="compact-heading"><h1 className="eyebrow">WORKSPACE / REPOSITORIOS</h1></div>
    {!!message && <p className="repository-notice" role="status">{message}</p>}
    {!!error && <p className="repository-notice error" role="alert">{error}</p>}
    {!catalog ? <p className="repository-notice" role="status">Cargando repositorios…</p>
      : !catalog.repositories.length ? <div className="repository-panel"><h2>Conecta tu primer repositorio</h2><p className="repository-muted">Configura sus credenciales y arranca la plataforma para habilitar estas acciones.</p><a className="repository-button" href="/setup">Ir a configuración</a></div>
        : !catalog.available ? <div className="repository-panel"><h2>Repositorios configurados</h2><p className="repository-muted">El análisis manual no está disponible con el runtime actual. Los repositorios siguen configurados para las tareas y revisiones que los utilizan.</p><ul className="repository-manager-list">{catalog.repositories.map(item => <li key={item.name}><strong>{item.display_name || item.name}</strong><span className="repository-muted">Rama base · {item.base_branch || "—"}</span></li>)}</ul></div>
        : <>
          <div className="repository-selector"><SearchSelect label="Repositorio" value={repositoryName} onChange={name => void selectRepository(name)} placeholder="Buscar repositorio por nombre…" options={catalog.repositories.map(item => ({ value: item.name, label: item.display_name || item.name, description: `${item.name} · Rama ${item.base_branch}` }))} /></div><div className="repository-selector repository-branch-controls"><SearchSelect label="Rama para el análisis" value={branch} onChange={setBranch} placeholder={branchLoading ? "Cargando ramas…" : "Buscar rama…"} options={branches.map(item => ({value: item.name, label: item.name, description: item.sha.slice(0, 10)}))} /><button type="button" className="repository-button secondary" disabled={branchLoading} onClick={() => setBranchRefresh(value => value + 1)}><RefreshCw size={13} /> Actualizar ramas</button><a className="repository-button secondary" href={`/runs?${new URLSearchParams({ repository: repositoryName })}`}>Ver en el Kanban <ArrowUpRight size={13} /></a></div>
          {branchError && <p role="alert" className="api-feedback">{branchError}</p>}
          {!branchLoading && !branchError && !branches.length && <p className="repository-muted">No hay ramas accesibles en este repositorio.</p>}
          <section aria-labelledby="actions-title"><div className="repository-section-heading"><div><h2 id="actions-title">Acciones del repositorio</h2><p className="repository-muted">Cada análisis genera un informe sobre el SHA de la rama seleccionada. Las correcciones se solicitan después.</p></div><button type="button" className="repository-button" onClick={() => openTypeEditor({title: "", prompt: "", agent: catalog.agents[0] || "", timeout_minutes: 30})}>Nuevo tipo de análisis</button></div><div className="repository-action-grid">{(repository?.actions || []).filter(action => action.id !== "corrections").map((action, index) => <article className="repository-action-card" key={action.id}><span>0{index + 1} / ANALIZAR</span><h3>{action.title}</h3><p className="repository-muted">{descriptions[action.id] || "Analiza este repositorio con el agente configurado."}</p><small>{action.agent} · {action.timeout_minutes} min máximo</small><button className="repository-button" type="button" disabled={saving || branchLoading || !branch} onClick={() => void launch(action.id)}>Ejecutar análisis <ArrowUpRight size={13} /></button><div className="repository-type-controls"><button className="repository-button secondary" type="button" onClick={() => openTypeEditor(catalog.templates.find(item => item.id === action.id) || action)}>Editar</button>{action.custom ? <button className="repository-button secondary" type="button" aria-label={`Eliminar tipo ${action.title}`} onClick={() => openTypeEditor(action, true)}>Eliminar</button> : <small>Incluido en Frog</small>}</div></article>)}</div></section>
          <section><button type="button" className="repository-button" onClick={() => setEvaluationPr("")}>Evaluar cambio</button></section>
          <RepositoryEvaluationSettings key={`settings:${repositoryName}`} repository={repositoryName} />
          {evaluationPr !== null && <ChangeEvaluationPanel key={`evaluation:${repositoryName}:${evaluationPr}`} repository={repositoryName} initialPr={evaluationPr} close={() => setEvaluationPr(null)} />}
          <section aria-labelledby="history-title"><div className="repository-section-heading"><div><h2 id="history-title">Historial de acciones</h2><p className="repository-muted">Informes, correcciones y PRs de este repositorio.</p></div><button type="button" className="repository-button secondary" onClick={() => void loadJobs(repositoryName)}><RefreshCw size={13} /> Actualizar</button></div>
            {jobMessage ? <p className="repository-notice">{jobMessage}</p> : <div>{jobs.map(job => <div className="repository-history-row" key={job.id}><div className="repository-history-copy"><strong>{job.title}</strong><small>{new Date(job.created_at).toLocaleString("es-ES")} · {job.agent}{job.error ? ` · ${job.error}` : ""}</small></div><span className="repository-status" data-status={job.status}>{job.status}</span><a className="repository-button secondary" href={monitorLink(job)}>Ver ejecución</a><button className="repository-button secondary" type="button" onClick={() => void openReport(job.id)}>Ver informe</button></div>)}</div>}
          </section>
        </>}
    {editingType && <AnalysisTypeEditor repositoryName={repositoryName} repositoryDefinition={repository?.actions.find(item => item.id === editingType.id)} overridden={repository?.actions.find(item => item.id === editingType.id)?.overridden} reset={async scope => {
      await api("/templates", "PUT", {action: editingType.id, repository: scope === "repository" ? repositoryName : null, template: null});
      await loadCatalog(repositoryName); setMessage("Valores restablecidos.");
    }} confirmDeletion={confirmTypeDeletion} initial={editingType} agents={catalog?.agents || []} close={() => setEditingType(null)} save={async (value, scope) => {
      const {id, title, prompt, agent, timeout_minutes} = value;
      const definition = {title, prompt, agent, timeout_minutes};
      if (id && (scope === "repository" || !value.custom)) {
        await api("/templates", "PUT", {action: id, repository: scope === "repository" ? repositoryName : null, template: {prompt, agent, timeout_minutes}});
      } else {
        await api(`/types${id ? `/${encodeURIComponent(id)}` : ""}`, id ? "PUT" : "POST", definition);
      }
      await loadCatalog(repositoryName); setMessage("Tipo de análisis guardado.");
    }} remove={async () => {
      await api(`/types/${encodeURIComponent(editingType.id!)}`, "DELETE");
      await loadCatalog(repositoryName); setMessage("Tipo eliminado. El historial se conserva.");
    }} />}
    <dialog ref={reportDialog} aria-labelledby="report-title" onClose={closeReport}
      onCancel={event => { event.preventDefault(); closeReport(); }}
      onClick={event => {
        if (event.target !== event.currentTarget) return;
        const bounds = event.currentTarget.getBoundingClientRect();
        if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) closeReport();
      }}>
      {selectedReport && <><div className="repository-section-heading"><div><p className="eyebrow">INFORME DEL REPOSITORIO</p><h2 id="report-title">{selectedReport.title} · {selectedReport.repository}</h2></div><button type="button" className="repository-button secondary" onClick={closeReport}>Cerrar</button></div>
        <p className="repository-muted">{selectedReport.status} · Rama {selectedReport.base_branch} · Revisión {selectedReport.base_sha || "por resolver"}</p>
        <div id="report-text">{selectedReport.report || selectedReport.error ? <MarkdownReport value={selectedReport.report || selectedReport.error || ""} /> : <p>El informe estará disponible cuando finalice la ejecución. Puedes seguir el progreso en los logs.</p>}</div>
        <div className="repository-report-actions">{selectedReport.pr_url && <button type="button" className="repository-button" onClick={() => {const number = selectedReport.pr_url?.match(/(?:pull|pull-requests)\/(\d+)/)?.[1] || ""; closeReport(); setEvaluationPr(number);}}>Evaluar este cambio</button>}<a className="repository-button secondary" href={downloadUrl || undefined} download={`${selectedReport.action}-${selectedReport.id}.md`}>Descargar .md</a><a className="repository-button secondary" href={monitorLink(selectedReport)}>Ver ejecución y logs</a>{selectedReport.pr_url && <a className="repository-button secondary" href={selectedReport.pr_url} target="_blank" rel="noopener noreferrer">Ver PR ↗</a>}
          {! ["corrections", "change-evaluation"].includes(selectedReport.action) && <button type="button" className="repository-button" disabled={selectedReport.status !== "SUCCESS" || !selectedReport.report || !repository?.can_create_pr || correcting} onClick={() => void enqueueCorrections()}>{correcting ? "Encolando…" : "Generar PR con correcciones"}</button>}</div>
        <p className="repository-muted">{repository?.publication_error || "La generación de PR ejecuta las correcciones y las pruebas en una rama aislada. GitHub recibe una PR en borrador; Bitbucket, una PR abierta para revisión."}</p><p id="report-message" role="status">{reportMessage}</p>
      </>}
    </dialog>
  </main>;
}

export { RepositoryPage as RepositoriesPage };
