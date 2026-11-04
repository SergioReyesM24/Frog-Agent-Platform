import { useEffect, useState } from "react";
import { ArrowDownToLine, ArrowUpRight, Braces, Check, Copy, FileCode2, GitCommitHorizontal } from "lucide-react";
import { ApiReference, CopyCode } from "./ApiReference";
import { MarkdownReport } from "./MarkdownReport";

type Schema = {properties?: Record<string, {type?: string; minLength?: number; maxLength?: number}>; required?: string[]};
type Documentation = {contract_version: string; repository: {revision: string | null; modified: boolean | null}; document_sha256: string; markdown: string; request_schema: Schema; native_enabled: boolean; task_runtime_backend?: string | null};

export function DocumentationPage() {
  const [document, setDocument] = useState<Documentation | null>(null);
  const [error, setError] = useState("");
  const [schemaView, setSchemaView] = useState("fields");
  const [copyMessage, setCopyMessage] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/documentation/native-tasks", {signal: controller.signal}).then(async response => {
      if (!response.ok) throw new Error("No se pudo cargar la documentación de esta instalación.");
      return response.json();
    }).then(setDocument).catch(reason => { if (!controller.signal.aborted) setError(reason.message); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (!document || !window.location.hash) return;
    window.document.getElementById(window.location.hash.slice(1))?.scrollIntoView?.({block: "start"});
  }, [document]);
  const introduction = document?.markdown.split(/^## /m)[0].replace(/^# .+\r?\n/, "").trim() || "";
  const sections = (document?.markdown.split(/^## /m).slice(1) || []).map((text, index) => ({
    id: text.split("\n")[0].trim() === "Antes de empezar" ? "native-task-setup" : `guide-${index + 1}`, title: text.split("\n")[0].trim(), markdown: `## ${text}`,
  }));
  async function copySchema() {
    try { await navigator.clipboard.writeText(JSON.stringify(document?.request_schema, null, 2)); setCopyMessage("Copiado"); }
    catch { setCopyMessage("No se pudo copiar. Selecciona el texto del esquema."); }
  }
  return <main className="api-docs">
    <header className="api-docs-heading">
      <span className="eyebrow">RECURSOS / DESARROLLADORES</span>
      <div className="api-docs-title"><div><h1>API de tareas<span>.</span></h1><p>Del primer request a una ejecución en Frog.</p></div>
        <a className="api-button" href="/runs">Abrir Kanban <ArrowUpRight size={15} /></a>
      </div>
      {document && <div className="api-docs-meta"><span className="api-version">Contrato v{document.contract_version}</span><span><GitCommitHorizontal size={14} /><code title={document.repository.revision || undefined}>{document.repository.revision?.slice(0, 8) || "Revisión no disponible"}</code></span>{document.repository.modified && <span className="api-local-changes">Cambios locales sin confirmar</span>}<span className="api-bundled">Incluida en tu instalación</span></div>}
    </header>
    {error && <p className="api-feedback" role="alert">{error}</p>}
    {!document && !error && <p role="status">Cargando documentación…</p>}
    {document && <div className="api-docs-layout">
      <aside className="api-docs-index"><nav aria-label="En esta guía"><p>EN ESTA GUÍA</p><a href="#overview"><span>01</span>Introducción</a>{sections.map((section, index) => <a href={`#${section.id}`} key={section.id}><span>{String(index + 2).padStart(2, "0")}</span>{section.title}</a>)}{document.native_enabled && <a href="#endpoint-reference"><span>↗</span>Endpoints</a>}<a href="#request-schema"><span>{String(sections.length + 2).padStart(2, "0")}</span>Referencia del body</a></nav>
        <div className="api-docs-export"><FileCode2 size={20} /><strong>Trabaja con el contrato</strong><p>Esquema y rutas de esta versión.</p>{document.native_enabled ? <a href="/api/documentation/native-tasks/openapi.json" download="frog-native-tasks-openapi.json">Descargar OpenAPI <ArrowDownToLine size={14} /></a> : <><span className="api-disabled-label">{document.task_runtime_backend === "local" ? "Creación de tareas no disponible en ejecución local" : "Creación de tareas desactivada"}</span><a href="#native-task-setup">Ver requisitos de activación <ArrowUpRight size={14} /></a></>}</div>
      </aside>
      <div className="api-docs-content">
        <section id="overview" className="api-docs-section api-docs-intro"><span className="api-section-label">INTRODUCCIÓN</span><h2>Una tarea. Un workflow. Tus agentes.</h2><MarkdownReport value={introduction} /><div className="api-endpoint-lead"><span>POST</span><code>/frog/tasks</code><small>Crear tarea y primera ejecución</small></div></section>
        {sections.map(section => <section className="api-docs-section" id={section.id} key={section.id}><MarkdownReport value={section.markdown} renderCode={(code, language) => <CopyCode code={code} language={language} />} /></section>)}
        {document.native_enabled && <ApiReference />}
        <section className="api-docs-section" id="request-schema">
          <div className="api-schema-heading"><div><span className="api-section-label">REFERENCIA</span><h2>Body de creación</h2><p>Campos admitidos por esta versión del contrato.</p></div><Braces size={26} /></div>
          <div className="api-schema"><div className="api-schema-toolbar"><div className="api-view-switch" role="group" aria-label="Vista del esquema"><button type="button" aria-pressed={schemaView === "fields"} onClick={() => setSchemaView("fields")}>Campos</button><button type="button" aria-pressed={schemaView === "json"} onClick={() => setSchemaView("json")}>JSON</button></div><span>application/json</span>{schemaView === "json" && <button className="api-copy" type="button" onClick={() => void copySchema()}>{copyMessage === "Copiado" ? <Check size={14} /> : <Copy size={14} />}Copiar esquema</button>}</div>
            {schemaView === "fields" ? <div className="api-fields">{Object.entries(document.request_schema.properties || {}).map(([name, field]) => <div className="api-field" key={name}><div><code>{name}</code><span>{field.type}</span>{document.request_schema.required?.includes(name) && <b>Obligatorio</b>}</div><p>{field.minLength !== undefined ? `Mínimo ${field.minLength}` : ""}{field.maxLength !== undefined ? ` · Máximo ${field.maxLength.toLocaleString("es-ES")} caracteres` : ""}</p></div>)}</div> : <pre className="api-schema-code"><code>{JSON.stringify(document.request_schema, null, 2)}</code></pre>}
          </div>{copyMessage && <p className="api-copy-feedback" role="status">{copyMessage}</p>}
        </section>
        <footer className="api-docs-footer"><details><summary>Identidad de esta documentación</summary><dl><dt>Revisión de fuente</dt><dd><code>{document.repository.revision || "No disponible"}</code></dd><dt>SHA-256 de documento y esquema</dt><dd><code>{document.document_sha256}</code></dd></dl></details></footer>
      </div>
    </div>}
  </main>;
}
