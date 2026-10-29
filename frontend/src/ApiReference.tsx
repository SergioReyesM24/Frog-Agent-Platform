import { useEffect, useState } from "react";
import { Check, ChevronDown, Copy } from "lucide-react";

export function CopyCode({ code, language = "" }: { code: string; language?: string }) {
  const [status, setStatus] = useState("");
  useEffect(() => { if (status) { const timer = setTimeout(() => setStatus(""), 2500); return () => clearTimeout(timer); } }, [status]);
  return <div className="api-code-block"><div className="api-code-toolbar"><span>{language || "Ejemplo"}</span><button type="button" aria-label="Copiar código" title="Copiar código" onClick={async () => {
    try { await navigator.clipboard.writeText(code); setStatus("Copiado"); } catch { setStatus("No se pudo copiar"); }
  }}>{status === "Copiado" ? <Check size={16} /> : <Copy size={16} />}<span role="status">{status}</span></button></div><pre><code>{code}</code></pre></div>;
}

type Field = {type?: string; description?: string; minLength?: number; maxLength?: number};
type Operation = {summary?: string; parameters?: {name: string; in: string; required?: boolean; schema?: Field}[]; requestBody?: {content?: {"application/json"?: {schema?: {properties?: Record<string, Field>; required?: string[]}}}}; responses?: Record<string, {description?: string}>};
type Contract = {paths: Record<string, Record<string, Operation>>};

function Endpoint({ path, method, operation }: {path: string; method: string; operation: Operation}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const parameters = operation.parameters || [];
  const schema = operation.requestBody?.content?.["application/json"]?.schema;
  const bodyFields = Object.entries(schema?.properties || {});
  const resolvedPath = path.replace(/\{([^}]+)\}/g, (_, name: string) => encodeURIComponent(values[`path:${name}`] || `{${name}}`));
  const headers = ['  -H "Authorization: Bearer $FROG_NATIVE_TOKEN"', ...parameters.filter(field => field.in === "header").map(field => `  -H '${field.name}: ${(values[`header:${field.name}`] || "clave-unica-001").replace(/'/g, "'\\''")}'`)];
  if (bodyFields.length) headers.push("  -H 'Content-Type: application/json'");
  const body = Object.fromEntries(bodyFields.map(([name]) => [name, values[`body:${name}`] || ""]));
  const code = [`curl -X ${method.toUpperCase()} "$FROG_URL${resolvedPath}"`, ...headers, ...(bodyFields.length ? [`  --data '${JSON.stringify(body, null, 2).replace(/'/g, "'\\''")}'`] : [])].join(" \\\n");
  return <details className={`api-operation api-operation-${method}`}><summary><span className="api-method">{method.toUpperCase()}</span><code>{path}</code><span className="api-operation-title">{operation.summary}</span><ChevronDown size={16} /></summary>
    <div className="api-operation-content"><p className="api-section-label">INPUTS</p>
      {parameters.map(field => <label className="api-input-field" key={`${field.in}:${field.name}`}><span><code>{field.name}</code><small>{field.in} · {field.schema?.type || "string"}{field.required ? " · Obligatorio" : " · Opcional"}</small></span><input value={values[`${field.in}:${field.name}`] || ""} placeholder={field.name} onChange={event => setValues({...values, [`${field.in}:${field.name}`]: event.target.value})} /></label>)}
      {bodyFields.map(([name, field]) => <label className="api-input-field" key={name}><span><code>{name}</code><small>body · {field.type}{schema?.required?.includes(name) ? " · Obligatorio" : " · Opcional"}{field.maxLength ? ` · Máx. ${field.maxLength}` : ""}</small></span>{name === "instructions" ? <textarea rows={3} value={values[`body:${name}`] || ""} onChange={event => setValues({...values, [`body:${name}`]: event.target.value})} /> : <input value={values[`body:${name}`] || ""} onChange={event => setValues({...values, [`body:${name}`]: event.target.value})} />}</label>)}
      {!parameters.length && !bodyFields.length && <p>Sin parámetros adicionales.{method === "post" ? " Body vacío." : ""}</p>}
      <p className="api-operation-help">Prepara el ejemplo con datos de prueba. No introduzcas secretos: esta página no envía solicitudes ni guarda estos valores.</p><CopyCode code={code} language="shell" />
      <div className="api-response-list">{Object.entries(operation.responses || {}).map(([status, response]) => <span key={status}><b>{status}</b> {response.description}</span>)}</div>
    </div></details>;
}

export function ApiReference() {
  const [contract, setContract] = useState<Contract | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/documentation/native-tasks/openapi.json", {signal: controller.signal}).then(async response => {
      if (!response.ok) throw new Error("No se pudo cargar la referencia de endpoints.");
      return response.json();
    }).then(setContract).catch(reason => {if (!controller.signal.aborted) setError(reason.message);});
    return () => controller.abort();
  }, []);
  return <section id="endpoint-reference" className="api-docs-section"><span className="api-section-label">REFERENCIA INTERACTIVA</span><h2>Endpoints</h2><p>Despliega una operación para ver sus inputs, respuestas y ejemplo de llamada.</p>{error && <p role="alert">{error}</p>}{!contract && !error && <p role="status">Cargando endpoints…</p>}{Object.entries(contract?.paths || {}).flatMap(([path, operations]) => Object.entries(operations).filter(([method]) => ["get", "post", "put", "patch", "delete"].includes(method)).map(([method, operation]) => <Endpoint key={`${method}:${path}`} path={path} method={method} operation={operation} />))}</section>;
}
