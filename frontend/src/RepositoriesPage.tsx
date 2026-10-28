import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowUpRight, RefreshCw } from "lucide-react";
import { SearchSelect } from "./SearchControls";

type Template = { id: string; title: string; prompt: string; agent: string; timeout_minutes: number; overridden?: boolean };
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
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "No se pudo completar la operación.");
  return data as T;
}

function safeUrl(value: string) {
  const candidate = value.trim();
  if (!candidate || /^(?:javascript|data|vbscript):/i.test(candidate)) return undefined;
  try { const url = new URL(candidate, window.location.href); return ["http:", "https:", "mailto:"].includes(url.protocol) ? candidate : undefined; }
  catch { return undefined; }
}

function InlineMarkdown({ source, depth = 0 }: { source: string; depth?: number }) {
  if (depth > 5) return <>{source}</>;
  const token = /(!?\[([^\]]+)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)|`([^`]+)`|\*\*([^*]+)\*\*|__([^_]+)__|~~([^~]+)~~|\*([^*]+)\*|_([^_]+)_)/g;
  const output: ReactNode[] = [];
  let cursor = 0;
  for (const match of source.matchAll(token)) {
    const index = match.index ?? cursor;
    if (index > cursor) output.push(source.slice(cursor, index));
    if (match[1].startsWith("![")) output.push(match[1]);
    else if (match[2] !== undefined) {
      const href = safeUrl(match[3]);
      output.push(href ? <a key={index} href={href} target="_blank" rel="noopener noreferrer" title={match[4]}><InlineMarkdown source={match[2]} depth={depth + 1} /></a> : match[1]);
    } else if (match[5] !== undefined) output.push(<code key={index}>{match[5]}</code>);
    else {
      const content = match[6] ?? match[7] ?? match[8] ?? match[9] ?? match[10];
      const Tag = match[6] !== undefined || match[7] !== undefined ? "strong" : match[8] !== undefined ? "del" : "em";
      output.push(<Tag key={index}><InlineMarkdown source={content} depth={depth + 1} /></Tag>);
    }
    cursor = index + match[0].length;
  }
  if (cursor < source.length) output.push(source.slice(cursor));
  return <>{output.map((part, index) => <Fragment key={index}>{part}</Fragment>)}</>;
}

function MarkdownReport({ value }: { value: string }) {
  const lines = value.replace(/\r\n?/g, "\n").replace(/([.!?])(?=#{1,6}\s)/g, "$1\n\n").split("\n");
  const blocks: ReactNode[] = [];
  const isList = (line: string) => /^\s*(?:[-+*]|\d+[.)])\s+/.test(line);
  const tableCells = (line: string) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map(cell => cell.replace(/\\\|/g, "|").trim());
  const isTableSeparator = (line: string) => /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line);
  for (let index = 0; index < lines.length;) {
    const line = lines[index];
    if (!line.trim()) { index++; continue; }
    const fence = line.match(/^\s{0,3}(```+|~~~+)(.*)$/);
    if (fence) {
      const code: string[] = [];
      index++;
      while (index < lines.length && !new RegExp(`^\\s{0,3}${fence[1][0]}{${fence[1].length},}\\s*$`).test(lines[index])) code.push(lines[index++]);
      if (index < lines.length) index++;
      blocks.push(<pre key={`code-${index}`}><code>{code.join("\n")}</code></pre>);
      continue;
    }
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (heading) { const Tag = `h${heading[1].length}` as keyof JSX.IntrinsicElements; blocks.push(<Tag key={`heading-${index}`}><InlineMarkdown source={heading[2]} /></Tag>); index++; continue; }
    if (/^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { blocks.push(<hr key={`hr-${index++}`} />); continue; }
    if (line.includes("|") && index + 1 < lines.length && isTableSeparator(lines[index + 1])) {
      const headers = tableCells(line);
      const alignments = tableCells(lines[index + 1]).map(cell => cell.startsWith(":") && cell.endsWith(":") ? "center" : cell.endsWith(":") ? "right" : "left");
      index += 2;
      const rows: string[][] = [];
      while (index < lines.length && lines[index].includes("|") && lines[index].trim()) rows.push(tableCells(lines[index++]));
      blocks.push(<div className="repository-markdown-table" key={`table-${index}`}><table><thead><tr>{headers.map((cell, column) => <th key={column} style={{ textAlign: alignments[column] as "left" | "center" | "right" }}><InlineMarkdown source={cell} /></th>)}</tr></thead><tbody>{rows.map((row, rowIndex) => <tr key={rowIndex}>{headers.map((_, column) => <td key={column} style={{ textAlign: alignments[column] as "left" | "center" | "right" }}><InlineMarkdown source={row[column] || ""} /></td>)}</tr>)}</tbody></table></div>);
      continue;
    }
    if (/^\s{0,3}>/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^\s{0,3}>/.test(lines[index])) quote.push(lines[index++].replace(/^\s{0,3}>\s?/, ""));
      blocks.push(<blockquote key={`quote-${index}`}><p><InlineMarkdown source={quote.join(" ")} /></p></blockquote>);
      continue;
    }
    if (isList(line)) {
      const ordered = /^\s*\d/.test(line);
      const items: ReactNode[] = [];
      while (index < lines.length && isList(lines[index]) && /^\s*\d/.test(lines[index]) === ordered) {
        const item = lines[index++].match(/^\s*(?:[-+*]|\d+[.)])\s+(.*)$/)![1];
        const task = item.match(/^\[([ xX])\]\s+(.*)$/);
        items.push(<li key={index}>{task && <><input type="checkbox" disabled checked={task[1].toLowerCase() === "x"} /> </>}<InlineMarkdown source={task?.[2] || item} /></li>);
      }
      const Tag = ordered ? "ol" : "ul";
      blocks.push(<Tag key={`list-${index}`}>{items}</Tag>);
      continue;
    }
    const paragraph = [line.trim()];
    index++;
    while (index < lines.length && lines[index].trim() && !/^\s{0,3}(?:#{1,6}\s|```+|~~~+|>|(?:-{3,}|\*{3,}|_{3,})\s*$)/.test(lines[index]) && !isList(lines[index])) paragraph.push(lines[index++].trim());
    blocks.push(<p key={`paragraph-${index}`}><InlineMarkdown source={paragraph.join(" ")} /></p>);
  }
  return <article className="repository-markdown">{blocks}</article>;
}

function monitorLink(job: Job) {
  const query = new URLSearchParams();
  if (job.execution_id) query.set("execution_id", job.execution_id);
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
  const [actionId, setActionId] = useState("");
  const [scope, setScope] = useState<"repository" | "common">("repository");
  const [template, setTemplate] = useState<{ prompt: string; agent: string; timeout_minutes: number }>({ prompt: "", agent: "", timeout_minutes: 30 });
  const [saving, setSaving] = useState(false);
  const [selectedReport, setSelectedReport] = useState<Job | null>(null);
  const [reportMessage, setReportMessage] = useState("");
  const [correcting, setCorrecting] = useState(false);
  const [downloadUrl, setDownloadUrl] = useState("");
  const reportDialog = useRef<HTMLDialogElement>(null);
  const query = useMemo(() => new URLSearchParams(window.location.search), []);
  const initialReportId = useRef(query.get("job"));
  const repository = catalog?.repositories.find(item => item.name === repositoryName);
  const commonTemplate = catalog?.templates.find(item => item.id === actionId);
  const repositoryTemplate = repository?.actions.find(item => item.id === actionId);
  const selectedTemplate = scope === "common" ? commonTemplate : repositoryTemplate;

  const loadCatalog = useCallback(async (preferred?: string) => {
    const value = await api<Catalog>("");
    setCatalog(value);
    const name = preferred || repositoryName || query.get("repository") || value.repositories[0]?.name || "";
    const selected = value.repositories.some(item => item.name === name) ? name : value.repositories[0]?.name || "";
    setRepositoryName(selected);
    if (!actionId) setActionId(value.templates[0]?.id || "");
    return { value, selected };
  }, [actionId, query, repositoryName]);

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
      setActionId(value.templates[0]?.id || "");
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
    if (!selectedTemplate) return;
    setTemplate({ prompt: selectedTemplate.prompt, agent: selectedTemplate.agent, timeout_minutes: selectedTemplate.timeout_minutes });
  }, [selectedTemplate?.id, selectedTemplate?.prompt, selectedTemplate?.agent, selectedTemplate?.timeout_minutes, scope]);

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
    setSaving(true); setError("");
    try {
      await api<Job>("/runs", "POST", { repository: repositoryName, action });
      setMessage("Análisis encolado. Puedes seguirlo en el Kanban o en el historial.");
      await loadJobs(repositoryName);
    } catch (reason) { setError((reason as Error).message); }
    finally { setSaving(false); }
  }

  async function saveTemplate(next: typeof template | null) {
    setSaving(true); setError("");
    try {
      await api<Template>("/templates", "PUT", { action: actionId, repository: scope === "common" ? null : repositoryName, template: next });
      const value = await api<Catalog>("");
      setCatalog(value);
      setMessage(next ? "Prompt guardado para las próximas ejecuciones." : "Plantilla restablecida.");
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
    <div className="repository-heading"><div><p className="eyebrow">WORKSPACE / REPOSITORIOS</p><h1>Una nueva mirada a tu código<span>.</span></h1><p className="repository-muted">Analiza tus repositorios. Revisa los hallazgos. Decide qué corregir.</p></div></div>
    {!!message && <p className="repository-notice" role="status">{message}</p>}
    {!!error && <p className="repository-notice error" role="alert">{error}</p>}
    {!catalog ? <p className="repository-notice" role="status">Cargando repositorios…</p>
      : !catalog.repositories.length ? <div className="repository-panel"><h2>Conecta tu primer repositorio</h2><p className="repository-muted">Configura sus credenciales y arranca la plataforma para habilitar estas acciones.</p><a className="repository-button" href="/setup">Ir a configuración</a></div>
        : !catalog.available ? <div className="repository-panel"><h2>Repositorios configurados</h2><p className="repository-muted">El análisis manual no está disponible con el runtime actual. Los repositorios siguen configurados para las tareas y revisiones que los utilizan.</p><ul className="repository-manager-list">{catalog.repositories.map(item => <li key={item.name}><strong>{item.display_name || item.name}</strong><span className="repository-muted">Rama base · {item.base_branch || "—"}</span></li>)}</ul></div>
        : <>
          <div className="repository-selector"><SearchSelect label="Repositorio" value={repositoryName} onChange={name => void selectRepository(name)} placeholder="Buscar repositorio por nombre…" options={catalog.repositories.map(item => ({ value: item.name, label: item.display_name || item.name, description: `${item.name} · Rama ${item.base_branch}` }))} /><span className="repository-muted">Rama base · {repository?.base_branch || "—"}</span><a className="repository-button secondary" href={`/runs?${new URLSearchParams({ repository: repositoryName })}`}>Ver en el Kanban <ArrowUpRight size={13} /></a></div>
          <section aria-labelledby="actions-title"><div className="repository-section-heading"><div><h2 id="actions-title">Acciones del repositorio</h2><p className="repository-muted">Cada análisis genera un informe. Las correcciones se solicitan después.</p></div></div><div className="repository-action-grid">{(repository?.actions || []).filter(action => action.id !== "corrections").map((action, index) => <article className="repository-action-card" key={action.id}><span>0{index + 1} / ANALIZAR</span><h3>{action.title}</h3><p className="repository-muted">{descriptions[action.id] || "Analiza este repositorio con el agente configurado."}</p><small>{action.agent} · {action.timeout_minutes} min máximo</small><button className="repository-button" type="button" disabled={saving} onClick={() => void launch(action.id)}>Ejecutar análisis <ArrowUpRight size={13} /></button></article>)}</div></section>
          <section aria-labelledby="prompt-title" className="repository-panel"><div className="repository-section-heading"><div><h2 id="prompt-title">Prompts y agentes</h2><p className="repository-muted">Comparte una plantilla o adapta el análisis a este repositorio.</p></div></div>
            <form onSubmit={event => { event.preventDefault(); void saveTemplate(template); }}><div className="repository-form-grid">
              <SearchSelect label="Acción" value={actionId} onChange={setActionId} options={catalog.templates.map(item => ({value: item.id, label: item.title}))} />
              <SearchSelect label="Aplicar a" value={scope} onChange={value => setScope(value as typeof scope)} options={[{value: "repository", label: "Este repositorio"}, {value: "common", label: "Plantilla común"}]} />
              <SearchSelect label="Agente" value={template.agent} onChange={agent => setTemplate(value => ({...value, agent}))} options={catalog.agents.map(agent => ({value: agent, label: agent}))} />
              <label>Tiempo máximo (minutos)<input type="number" min={1} max={120} required value={template.timeout_minutes} onChange={event => setTemplate(value => ({ ...value, timeout_minutes: Number(event.target.value) }))} /></label></div>
              <label className="prompt-label" htmlFor="prompt-text">Instrucciones del agente <span className="repository-muted">{scope === "common" ? "Plantilla compartida" : repositoryTemplate?.overridden ? "Personalizado para este repositorio" : "Heredado de la plantilla común"}</span></label><textarea id="prompt-text" rows={9} maxLength={50000} required value={template.prompt} onChange={event => setTemplate(value => ({ ...value, prompt: event.target.value }))} />
              <div className="repository-editor-actions"><span className="repository-muted">{scope === "common" ? "Afecta a los repositorios que heredan esta plantilla. Las ejecuciones ya encoladas no cambian." : "Solo afecta a las próximas ejecuciones de este repositorio."}</span><button className="repository-button secondary" type="button" disabled={saving} onClick={() => void saveTemplate(null)}>{scope === "common" ? "Restablecer plantilla base" : "Usar plantilla común"}</button><button className="repository-button" type="submit" disabled={saving}>Guardar prompt</button></div>
            </form>
          </section>
          <section aria-labelledby="history-title"><div className="repository-section-heading"><div><h2 id="history-title">Historial de acciones</h2><p className="repository-muted">Informes, correcciones y PRs de este repositorio.</p></div><button type="button" className="repository-button secondary" onClick={() => void loadJobs(repositoryName)}><RefreshCw size={13} /> Actualizar</button></div>
            {jobMessage ? <p className="repository-notice">{jobMessage}</p> : <div>{jobs.map(job => <div className="repository-history-row" key={job.id}><div className="repository-history-copy"><strong>{job.title}</strong><small>{new Date(job.created_at).toLocaleString("es-ES")} · {job.agent}{job.error ? ` · ${job.error}` : ""}</small></div><span className="repository-status" data-status={job.status}>{job.status}</span><a className="repository-button secondary" href={monitorLink(job)}>Ver ejecución</a><button className="repository-button secondary" type="button" onClick={() => void openReport(job.id)}>Ver informe</button></div>)}</div>}
          </section>
        </>}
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
        <div className="repository-report-actions"><a className="repository-button secondary" href={downloadUrl || undefined} download={`${selectedReport.action}-${selectedReport.id}.md`}>Descargar .md</a><a className="repository-button secondary" href={monitorLink(selectedReport)}>Ver ejecución y logs</a>{selectedReport.pr_url && <a className="repository-button secondary" href={selectedReport.pr_url} target="_blank" rel="noopener noreferrer">Ver PR ↗</a>}
          {selectedReport.action !== "corrections" && <button type="button" className="repository-button" disabled={selectedReport.status !== "SUCCESS" || !selectedReport.report || !repository?.can_create_pr || correcting} onClick={() => void enqueueCorrections()}>{correcting ? "Encolando…" : "Generar PR con correcciones"}</button>}</div>
        <p className="repository-muted">{repository?.publication_error || "La generación de PR ejecuta las correcciones y las pruebas en una rama aislada. GitHub recibe una PR en borrador; Bitbucket, una PR abierta para revisión."}</p><p id="report-message" role="status">{reportMessage}</p>
      </>}
    </dialog>
  </main>;
}

export { RepositoryPage as RepositoriesPage };
