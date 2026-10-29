import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { SearchSelect } from "./SearchControls";

export type AnalysisDefinition = {id?: string; title: string; prompt: string; agent: string; timeout_minutes: number; custom?: boolean};
export type AnalysisScope = "common" | "repository";

export function AnalysisTypeEditor({initial, agents, save, remove, close, confirmDeletion = false, repositoryName, repositoryDefinition, overridden, reset}: {
  initial: AnalysisDefinition; agents: string[]; save: (value: AnalysisDefinition, scope: AnalysisScope) => Promise<void>;
  remove: () => Promise<void>; close: () => void; confirmDeletion?: boolean;
  repositoryName?: string; repositoryDefinition?: AnalysisDefinition; overridden?: boolean;
  reset: (scope: AnalysisScope) => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [value, setValue] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [scope, setScope] = useState<AnalysisScope>("common");
  const builtIn = Boolean(initial.id && !initial.custom);
  const canDelete = Boolean(initial.id && initial.custom);
  const [deleting, setDeleting] = useState(confirmDeletion && canDelete);
  useEffect(() => {dialog.current?.showModal(); const overflow = document.body.style.overflow; document.body.style.overflow = "hidden"; return () => {document.body.style.overflow = overflow;};}, []);
  async function submit() {
    if (busy) return;
    setBusy(true); setError("");
    try { if (deleting) await remove(); else await save(value, scope); close(); }
    catch (reason) {setError((reason as Error).message);}
    finally {setBusy(false);}
  }
  async function restore() {
    if (busy) return;
    setBusy(true); setError("");
    try {await reset(scope); close();}
    catch (reason) {setError((reason as Error).message);}
    finally {setBusy(false);}
  }
  return <dialog ref={dialog} className="task-drawer" aria-labelledby="analysis-editor-title" onCancel={event => {event.preventDefault(); if (!busy) close();}}
    onClick={event => {
      if (busy || event.target !== event.currentTarget) return;
      const bounds = event.currentTarget.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) close();
    }}>
    <form noValidate={deleting} onSubmit={event => {event.preventDefault(); void submit();}}>
      <header className="task-drawer-header"><div><span className="eyebrow">{builtIn ? "ANÁLISIS INCLUIDO EN FROG" : "TIPO DE ANÁLISIS PROPIO"}</span><h2 id="analysis-editor-title">{deleting ? "Eliminar tipo de análisis" : initial.id ? "Editar tipo de análisis" : "Nuevo tipo de análisis"}</h2></div><button type="button" className="repository-button secondary" aria-label="Cerrar editor" disabled={busy} onClick={close}><X size={16} /></button></header>
      <div className="task-drawer-body">
        {deleting ? <p>Se eliminará «{initial.title}» de los tipos disponibles y sus personalizaciones. Los informes y las ejecuciones existentes se conservarán.</p> : <>
          {initial.id && repositoryName && <SearchSelect label="Aplicar a" value={scope} onChange={next => {
            const selected = next as AnalysisScope;
            setScope(selected); setValue(selected === "repository" ? repositoryDefinition || initial : initial);
          }} options={[{value: "common", label: "Todos los repositorios"}, {value: "repository", label: `Solo este repositorio · ${repositoryName}`}]} />}
          <p className="repository-muted">{scope === "repository" ? overridden ? "Personalizado para este repositorio." : "Este repositorio hereda los valores de la plantilla común." : "Plantilla común para los repositorios que no tengan una personalización."} Los cambios afectan a las próximas ejecuciones.</p>
          {builtIn && <p className="repository-muted">Este análisis viene incluido en Frog. Puedes editar sus instrucciones, agente y tiempo máximo; su nombre se conserva y no se puede eliminar.</p>}
          <label>Nombre del análisis<input autoFocus required readOnly={builtIn || scope === "repository"} maxLength={150} value={value.title} onChange={event => setValue({...value, title: event.target.value})} /></label>
          <SearchSelect label="Agente del análisis" value={value.agent} onChange={agent => setValue({...value, agent})} options={agents.map(agent => ({value: agent, label: agent}))} />
          <label>Tiempo máximo en minutos<input type="number" min={1} max={120} required value={value.timeout_minutes} onChange={event => setValue({...value, timeout_minutes: Number(event.target.value)})} /></label>
          <label>Instrucciones del análisis<textarea required rows={10} maxLength={50000} value={value.prompt} onChange={event => setValue({...value, prompt: event.target.value})} /></label>
          <p className="repository-muted">El análisis tiene acceso de solo lectura. Las correcciones y la PR se solicitan después desde el informe.</p>
          {initial.id && (scope === "repository" || builtIn) && <button type="button" className="repository-button secondary" disabled={busy || (scope === "repository" && !overridden)} onClick={() => void restore()}>{scope === "repository" ? "Usar valores comunes" : "Restablecer valores de Frog"}</button>}
        </>}
        {error && <p className="api-feedback" role="alert">{error}</p>}
      </div>
      <footer className="task-drawer-footer">{canDelete && scope === "common" && !deleting && <button type="button" className="repository-button secondary" disabled={busy} onClick={() => setDeleting(true)}>Eliminar tipo</button>}<button type="button" className="repository-button secondary" disabled={busy} onClick={close}>Cancelar</button><button className="repository-button" type="submit" disabled={busy}>{busy ? "Guardando…" : deleting ? "Confirmar eliminación" : "Guardar tipo de análisis"}</button></footer>
    </form>
  </dialog>;
}
