import { useEffect, useState } from "react";
import { MarkdownReport } from "./MarkdownReport";

type Documentation = {contract_version: string; repository: {revision: string | null; modified: boolean | null}; document_sha256: string; markdown: string; request_schema: object; native_enabled: boolean};

export function DocumentationPage() {
  const [document, setDocument] = useState<Documentation | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/documentation/native-tasks", {signal: controller.signal}).then(async response => {
      if (!response.ok) throw new Error("No se pudo cargar la documentación de esta instalación.");
      return response.json();
    }).then(setDocument).catch(reason => { if (!controller.signal.aborted) setError(reason.message); });
    return () => controller.abort();
  }, []);
  return <main className="repository-page documentation-page">
    <header className="repository-page-heading"><p className="eyebrow">DOCUMENTACIÓN / API</p><h1>API de tareas</h1><p>El contrato y los ejemplos que acompañan a esta instalación.</p></header>
    {error && <p role="alert">{error}</p>}
    {!document && !error && <p role="status">Cargando documentación…</p>}
    {document && <>
      <section className="repository-panel"><p>Contrato <strong>{document.contract_version}</strong> · Revisión <code>{document.repository.revision || "no disponible"}</code>{document.repository.modified && " · Cambios locales sin confirmar"}</p>
        <details><summary>Identificador del documento</summary><code>{document.document_sha256}</code></details>
        {document.native_enabled ? <a href="/api/documentation/native-tasks/openapi.json" download="frog-native-tasks-openapi.json">Descargar OpenAPI de esta instalación</a> : <p>La API nativa está deshabilitada. Configúrala y aplica los cambios para lanzar tareas y exportar OpenAPI.</p>}
        <p><a href="/runs">Ir al Kanban</a></p>
      </section>
      <MarkdownReport value={document.markdown} />
      <details className="repository-panel"><summary>Esquema JSON del body de creación</summary><pre>{JSON.stringify(document.request_schema, null, 2)}</pre></details>
    </>}
  </main>;
}
