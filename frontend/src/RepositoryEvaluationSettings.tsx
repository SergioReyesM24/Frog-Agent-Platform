import {useEffect, useRef, useState} from "react";

type Target = {url?: string; ci?: {token_env: string; url_templates: string[]; max_age_seconds: number}; evidence?: {enabled:boolean;retention_days:number;mask_selectors:string[]}; agent: string; timeout_minutes?: number; readiness_timeout_seconds?: number};
type Settings = {revision: number; agents: string[]; settings: {automation?: {trigger: string; environment?: string}; environments?: Record<string, Target>}; credential_configured: Record<string,boolean>};
async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {credentials:"same-origin", ...init});
  const value = await response.json();
  if (!response.ok) throw new Error(response.status === 401 ? "Inicia sesión como administrador para configurar la evaluación." : typeof value.detail === "string" ? value.detail : "Revisa los campos de configuración.");
  return value;
}
export function RepositoryEvaluationSettings({repository}: {repository: string}) {
  const timerRef = useRef<number | null>(null);
  useEffect(()=>()=>{if(timerRef.current !== null)window.clearInterval(timerRef.current);},[]);
  const [open,setOpen] = useState(false), [saved,setSaved] = useState(false), [busy,setBusy] = useState(false);
  const [data,setData] = useState<Settings|null>(null), [message,setMessage] = useState("");
  const [name,setName] = useState("candidate"), [mode,setMode] = useState("fixed"), [url,setUrl] = useState("");
  const [agent,setAgent] = useState("reviewer"), [templates,setTemplates] = useState("");
  const [tokenEnv,setTokenEnv] = useState("FROG_DEPLOYMENT_PREVIEW_TOKEN"), [credential,setCredential] = useState("");
  const [trigger,setTrigger] = useState("manual");
  const [capture,setCapture]=useState(false),[retention,setRetention]=useState(7),[masks,setMasks]=useState("");
  const hasCredential = Boolean(data?.credential_configured[name] && data.settings.environments?.[name]?.ci?.token_env === tokenEnv);
  function choose(next: string, value: Settings) {
    const target = value.settings.environments?.[next];
    setName(next);setMode(target?.ci ? "ci" : "fixed");setUrl(target?.url || "");setAgent(target?.agent || value.agents[0] || "reviewer");
    setTemplates(target?.ci?.url_templates.join("\n") || "");setTokenEnv(target?.ci?.token_env || `FROG_DEPLOYMENT_${repository.replace(/[^A-Za-z0-9]/g,"_").toUpperCase()}_${next.replace(/[^A-Za-z0-9]/g,"_").toUpperCase()}_TOKEN`);
    setCredential("");setSaved(false);
    setCapture(target?.evidence?.enabled || false);setRetention(target?.evidence?.retention_days || 7);setMasks(target?.evidence?.mask_selectors.join("\n") || "");
  }
  async function load() {
    setOpen(true);setBusy(true);setMessage("");
    try {
      const value = await api<Settings>(`/api/change-evaluations/configuration?${new URLSearchParams({repository})}`);
      setData(value);setTrigger(value.settings.automation?.trigger || "manual");choose(value.settings.automation?.environment || Object.keys(value.settings.environments || {})[0] || "candidate",value);
    } catch (error) {setMessage((error as Error).message);}
    finally {setBusy(false);}
  }
  async function save(event: React.FormEvent) {
    event.preventDefault();if(!data)return;setBusy(true);setMessage("");
    const previous = data.settings.environments?.[name];
    const budget = {agent,timeout_minutes:previous?.timeout_minutes || 15,readiness_timeout_seconds:previous?.readiness_timeout_seconds || 300,evidence:{enabled:capture,retention_days:retention,mask_selectors:masks.split("\n").map(v=>v.trim()).filter(Boolean)}};
    const target = mode === "fixed" ? {...budget,url} : {...budget,ci:{token_env:tokenEnv,url_templates:templates.split("\n").map(v=>v.trim()).filter(Boolean),max_age_seconds:previous?.ci?.max_age_seconds || 3600}};
    try {
      await api("/api/change-evaluations/configuration",{method:"PUT",headers:{"Content-Type":"application/json","If-Match":String(data.revision)},body:JSON.stringify({repository,environment:name,target,automation:{trigger,environment:trigger==="pull_request" ? name : undefined},credential:credential || undefined})});
      setCredential("");setSaved(true);setMessage("Configuración guardada. Aplica los cambios para activarla.");
    } catch(error) {setMessage((error as Error).message);}
    finally {setBusy(false);}
  }
  async function apply() {
    setBusy(true);
    try {
      await api("/api/setup/apply",{method:"POST"});
      setMessage("Aplicación solicitada. Esperando al trabajo actual…");
      const timer = window.setInterval(async()=>{
        try {
          const state=await api<{state:string;message:string}>("/api/setup/activation");
          setMessage(state.state === "active" ? "Configuración de evaluación activa." : state.message);
          if(["active","failed"].includes(state.state)){window.clearInterval(timer);setBusy(false);setSaved(false);}
        } catch(error){window.clearInterval(timer);setBusy(false);setMessage((error as Error).message);}
      },1500);
      timerRef.current = timer;
    } catch(error){setBusy(false);setMessage((error as Error).message);}
  }
  return <section className="repository-evaluation" aria-label="Configuración de evaluación del repositorio">
    <button className="repository-button secondary" type="button" onClick={()=>open ? setOpen(false) : void load()}>{open ? "Cerrar configuración de evaluación" : "Configurar evaluación"}</button>
    {open && <><h2>Evaluación · {repository}</h2>{message && <p role="status">{message}</p>}{busy && !data && <p>Cargando configuración…</p>}{data && <form onSubmit={event=>void save(event)}>
      <label>Entorno de evaluación<input list="evaluation-environments" value={name} onChange={event=>choose(event.target.value,data)} pattern="[A-Za-z0-9_-]{1,100}" required disabled={busy}/><datalist id="evaluation-environments">{Object.keys(data.settings.environments||{}).map(value=><option key={value} value={value}/>)}</datalist></label>
      <label>Cuándo evaluar<select value={trigger} onChange={event=>setTrigger(event.target.value)} disabled={busy}><option value="manual">Manualmente</option><option value="pull_request">Al publicar la PR de una tarea de Frog</option></select></label>
      <p>La política se aplicará a las tareas nuevas. La evaluación automática utilizará el entorno «{name}» y exigirá criterios de aceptación.</p>
      <label>Cómo localizar el despliegue<select value={mode} onChange={event=>setMode(event.target.value)} disabled={busy}><option value="fixed">URL fija con comprobación de SHA</option><option value="ci">El CI comunica el despliegue de cada PR</option></select></label>
      {mode === "fixed" ? <><label>URL de la aplicación<input type="url" value={url} onChange={event=>setUrl(event.target.value)} required disabled={busy}/></label><p>La aplicación debe responder en /deployment con ready y commit_sha.</p></> : <>
        <label>Plantillas de URL permitidas · una por línea<textarea rows={3} value={templates} onChange={event=>setTemplates(event.target.value)} placeholder="https://pr-{pull_request}.preview.example" required disabled={busy}/></label>
        <p>Solo se sustituyen {'{pull_request}'} y {'{head_sha}'}. El CI debe enviar exactamente una URL permitida.</p>
        <label>Referencia de credencial del CI<input value={tokenEnv} onChange={event=>setTokenEnv(event.target.value)} pattern="FROG_DEPLOYMENT_[A-Z0-9_]{1,100}" required disabled={busy}/></label>
        <label>Credencial del CI<input type="password" autoComplete="new-password" value={credential} onChange={event=>setCredential(event.target.value)} required={!hasCredential} minLength={32} placeholder={hasCredential ? "Configurada · dejar en blanco para conservar" : "Introduce un token exclusivo de al menos 32 caracteres"} disabled={busy}/></label>
        <p>Guarda este mismo token en los secretos de tu CI. Frog no vuelve a mostrarlo y no lo entrega al agente. El CI notificará POST /api/change-evaluations/deployments con repositorio, entorno, PR, SHA, URL, digest de imagen, deployment_id, deployed_at y expires_at. En este modo el CI acredita la identidad; la aplicación no necesita /deployment.</p>
      </>}
      <label>Agente evaluador<select value={agent} onChange={event=>setAgent(event.target.value)} disabled={busy}>{data.agents.map(value=><option key={value} value={value}>{value}</option>)}</select></label>
      <label><span>Conservar capturas por criterio</span><input type="checkbox" checked={capture} onChange={event=>setCapture(event.target.checked)} disabled={busy}/></label>
      {capture && <><label>Días de conservación<input type="number" min={1} max={30} value={retention} onChange={event=>setRetention(Number(event.target.value))} required disabled={busy}/></label><label>Selectores CSS que se ocultarán · uno por línea<textarea value={masks} onChange={event=>setMasks(event.target.value)} rows={3} disabled={busy} placeholder="[data-personal-information]"/></label><p>Hasta 30 PNG por evaluación, 512 KiB por imagen y 8 MiB en total. El helper oculta contraseñas y elementos marcados data-frog-private o data-sensitive, además de estos selectores. Usa cuentas y datos de prueba: las máscaras no garantizan que todos los datos sensibles queden ocultos. Las capturas caducadas conservan su referencia histórica.</p></>}
      <button className="repository-button" disabled={busy || saved} type="submit">Guardar configuración de evaluación</button>{saved && <button className="repository-button" type="button" disabled={busy} onClick={()=>void apply()}>Aplicar configuración de evaluación</button>}
      <button className="repository-button secondary" type="button" disabled={busy} onClick={()=>void load()}>Recargar configuración</button>
    </form>}</>}
  </section>;
}
