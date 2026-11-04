import {useEffect,useState} from "react";
type Capture = {id:string;criterion_id:string;label:string;width:number;height:number;sha256:string;expires_at:string;expired:boolean};
export function EvaluationEvidence({evaluationId,status}:{evaluationId:string;status:string}) {
  const [captures,setCaptures]=useState<Capture[]>([]),[error,setError]=useState(""),[loading,setLoading]=useState(true);
  useEffect(()=>{
    let active=true;
    async function load(){
      try {
        const response=await fetch(`/api/change-evaluations/${encodeURIComponent(evaluationId)}/screenshots`,{credentials:"same-origin"});
        if(!response.ok)throw new Error(response.status===401 ? "Inicia sesión como administrador para ver las capturas." : "No se pudieron cargar las capturas. Recarga la página para reintentar.");
        const rows:Capture[]=await response.json();if(!Array.isArray(rows))throw new Error("Respuesta de capturas no válida.");if(active){setCaptures(rows);setError("");}
      }catch(reason){if(active)setError((reason as Error).message);}
      finally{if(active)setLoading(false);}
    }
    setCaptures([]);setLoading(true);void load();
    const timer=["WAITING_FOR_DEPLOYMENT","WAITING_FOR_ENVIRONMENT","QUEUED","RUNNING"].includes(status) ? window.setInterval(load,5000) : null;
    return()=>{active=false;if(timer!==null)window.clearInterval(timer);};
  },[evaluationId,status]);
  return <section aria-label="Capturas de la evaluación"><h3>Evidencia visual</h3>{loading && <p role="status">Cargando capturas…</p>}{error && <p role="status">{error}</p>}{!loading && !error && !captures.length && <p>No hay capturas conservadas para esta evaluación. Solo se generan cuando están habilitadas en su entorno.</p>}
    <div className="evaluation-captures">{captures.map(capture=>{
      const url=`/api/change-evaluations/${encodeURIComponent(evaluationId)}/screenshots/${capture.id}`;
      return <figure key={capture.id}>{capture.expired ? <p>Captura caducada</p> : <a href={url} target="_blank" rel="noreferrer" aria-label={`Ampliar ${capture.criterion_id}: ${capture.label}`}><img src={url} loading="lazy" alt={`${capture.criterion_id}: ${capture.label}`} onError={()=>setError("Una captura no está disponible o ha caducado. Recarga la página para actualizar su estado.")}/></a>}
        <figcaption><strong>{capture.criterion_id}</strong> · {capture.label}<p>{capture.width} × {capture.height} · Caduca {new Date(capture.expires_at).toLocaleString("es-ES")}</p><details><summary>Huella del archivo</summary><code>{capture.sha256}</code></details>{!capture.expired && <a href={`${url}?download=true`} download>Descargar captura PNG</a>}</figcaption></figure>;
    })}</div></section>;
}
