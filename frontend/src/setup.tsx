import { useEffect, useMemo, useRef, useState } from "react";
import { SearchField, SearchSelect } from "./SearchControls";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CircleHelp,
  Code2,
  GitPullRequest,
  KeyRound,
  LoaderCircle,
  Rocket,
  ShieldCheck,
  Workflow,
} from "lucide-react";
import jiraLogo from "./assets/integrations/jira.svg";
import bitbucketLogo from "./assets/integrations/bitbucket.svg";
import githubLogo from "./assets/integrations/github.svg";
import linearLogo from "./assets/integrations/linear.svg";

type Backend = "codex_cli" | "claude_code";
type Provider = "jira" | "bitbucket" | "linear" | "github";
const integrationLogos: Record<Provider, string> = { jira: jiraLogo, bitbucket: bitbucketLogo, github: githubLogo, linear: linearLogo };

function IntegrationLogo({ provider }: { provider: Provider }) {
  return <img className={`integration-logo integration-logo--${provider}`} src={integrationLogos[provider]} width={21} height={21} alt="" aria-hidden="true" />;
}
type CodexProvider = "openai" | "azure";
type JiraBinding = { project_key: string; component: string; repository: string };
type JiraTypeBranch = { issue_type: string; base_branch: string };
type ForgeRepository = {
  id: string;
  external_id?: string;
  name: string;
  display_name?: string;
  owner?: string;
  full_name?: string;
  project_key?: string;
  slug?: string;
  clone_url: string;
  default_branch: string;
  private: string;
};
type Options = {
  credential_storage?: "database" | "files";
  runtime_backend?: string;
  model_credentials?: Partial<Record<Backend, boolean>>;
  claude_code?: { base_url: string; model?: string };
  config_exists: boolean;
  config_path: string;
  workspace_root: string;
  repository: {
    name: string;
    local_path: string;
    url: string;
    base_branch: string;
    credentials_configured: boolean;
  };
  repositories: RepositoryOption[];
  selected_cli: Backend;
  codex_cli: {
    provider: CodexProvider;
    base_url: string;
    model: string;
    azure_credentials_configured: boolean;
  };
  cli: Record<Backend, { installed: boolean }>;
  jira: {
    jql_mode?: "projects" | "custom";
    bindings?: JiraBinding[];
    base_branch_rules?: JiraTypeBranch[];
    enabled: boolean;
    base_url: string;
    project_key: string;
    repository: string;
    jql: string;
    ready_label: string;
    poll_interval_seconds: number;
    credentials_configured: boolean;
  };
  bitbucket: {
    enabled: boolean;
    base_url: string;
    poll_interval_seconds: number;
    credentials_configured: boolean;
    username_configured: boolean;
    repositories: ForgeRepository[];
    available_repositories: ForgeRepository[];
  };
  linear: {
    enabled: boolean;
    endpoint: string;
    team_id: string;
    project_id: string;
    repository: string;
    ready_label: string;
    poll_interval_seconds: number;
    credentials_configured: boolean;
  };
  github: {
    enabled: boolean;
    api_url: string;
    owner: string;
    repository: string;
    poll_interval_seconds: number;
    credentials_configured: boolean;
    repositories: ForgeRepository[];
    available_repositories: ForgeRepository[];
  };
  capabilities: Record<string, string>;
};

type RepositoryOption = {
  name: string;
  display_name?: string;
  local_path: string;
  url: string;
  base_branch: string;
  credentials_configured: boolean;
};

type RepositoryDraft = {
  name: string;
  local_path: string;
  url: string;
  base_branch: string;
  git_username: string;
  git_token: string;
};

const steps = [
  { title: "CLI", subtitle: "Agente", icon: Code2 },
  { title: "Tecnologías", subtitle: "Servicios", icon: Workflow },
  { title: "Conexión", subtitle: "Credenciales", icon: KeyRound },
  { title: "Alcance", subtitle: "Listo para arrancar", icon: Rocket },
];

const initialForm = {
  claudeBaseUrl: "https://api.anthropic.com",
  claudeModel: "",
  jiraBindings: [] as JiraBinding[],
  jiraTypeBranches: [] as JiraTypeBranch[],
  apiKey: "",
  backend: "codex_cli" as Backend,
  codexProvider: "openai" as CodexProvider,
  codexBaseUrl: "",
  codexModel: "",
  azureOpenAiKey: "",
  cliAuthenticated: false,
  jiraEnabled: false,
  bitbucketEnabled: false,
  linearEnabled: false,
  githubEnabled: false,
  jiraBaseUrl: "https://your-domain.atlassian.net",
  jiraToken: "",
  jiraJql: "project = PROJECT",
  jiraJqlMode: "projects" as "projects" | "custom",
  jiraReadyLabel: "agent-ready",
  jiraInterval: 30,
  repositoryName: "my-repository",
  workspaceRoot: "./workspaces",
  bitbucketBaseUrl: "https://bitbucket.example.com",
  bitbucketUsername: "",
  bitbucketToken: "",
  bitbucketInterval: 60,
  linearEndpoint: "https://api.linear.app/graphql",
  linearToken: "",
  linearTeamId: "",
  linearProjectId: "",
  linearRepositoryName: "",
  linearReadyLabel: "agent-ready",
  linearInterval: 30,
  githubApiUrl: "https://api.github.com",
  githubToken: "",
  githubOwner: "",
  githubRepository: "",
  githubRepositories: [] as ForgeRepository[],
  bitbucketRepositories: [] as ForgeRepository[],
  githubInterval: 60,
};

type Form = typeof initialForm;

function forgeCatalogName(provider: "github" | "bitbucket", repository: ForgeRepository) {
  const scope = provider === "github" ? repository.owner ?? "" : repository.project_key ?? "";
  const name = provider === "github" ? repository.name : repository.slug ?? repository.name;
  return `${provider}-${scope.length}-${scope}-${name}`;
}

function forgeCatalogOption(provider: "github" | "bitbucket", repository: ForgeRepository): RepositoryOption {
  return {
    name: forgeCatalogName(provider, repository),
    display_name: repository.display_name ?? repository.full_name ?? `${repository.project_key}/${repository.slug}`,
    local_path: `./workspaces/forge-repositories/${provider}/${repository.id.replace("/", "--")}`,
    url: repository.clone_url,
    base_branch: repository.default_branch,
    credentials_configured: true,
  };
}

const emptyRepositoryDraft = (): RepositoryDraft => ({
  name: "",
  local_path: "",
  url: "",
  base_branch: "main",
  git_username: "",
  git_token: "",
});

async function request<T>(
  url: string,
  body?: unknown,
  method: "GET" | "POST" | "PUT" | "DELETE" = body ? "POST" : "GET",
  extraHeaders?: Record<string, string>,
): Promise<T> {
  const response = await fetch(url, {
    method,
    headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...extraHeaders },
    body: body ? JSON.stringify(body) : undefined,
  });
  const payload = await response.json();
  if (!response.ok) {
    const detail = payload.detail;
    throw new Error(typeof detail === "string" ? detail : Array.isArray(detail)
      ? detail.map((item: { msg?: string }) => item.msg || "Campo no válido").join(". ")
      : "No se pudo completar la operación.");
  }
  return payload as T;
}

function TextField({
  label,
  value,
  onChange,
  type = "text",
  placeholder,
  required,
  hint,
  disabled,
}: {
  label: string;
  value: string | number;
  onChange: (value: string) => void;
  type?: string;
  placeholder?: string;
  required?: boolean;
  hint?: string;
  disabled?: boolean;
}) {
  return (
    <label className="field">
      <span>
        {label}
        {required && <b className="required"> *</b>}
      </span>
      <input
        type={type}
        value={value}
        placeholder={placeholder}
        required={required}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
      />
      {hint && <small>{hint}</small>}
    </label>
  );
}

function NumberField({
  label,
  value,
  onChange,
  min,
  hint,
}: {
  label: string;
  value: number;
  onChange: (value: number) => void;
  min: number;
  hint?: string;
}) {
  return (
    <label className="field field-number">
      <span>{label}</span>
      <div className="number-input">
        <input
          type="number"
          min={min}
          value={value}
          onChange={(event) => onChange(Number(event.target.value))}
        />
        <span>segundos</span>
      </div>
      {hint && <small>{hint}</small>}
    </label>
  );
}

function Notice({
  kind,
  children,
}: {
  kind: "success" | "error" | "info";
  children: React.ReactNode;
}) {
  return (
    <div className={`notice ${kind}`} role="status">
      {kind === "success" ? (
        <Check size={16} />
      ) : kind === "error" ? (
        <CircleHelp size={16} />
      ) : (
        <ShieldCheck size={16} />
      )}
      <span>{children}</span>
    </div>
  );
}

function RepositoryPicker({
  label,
  value,
  repositories,
  onChange,
}: {
  label: string;
  value: string;
  repositories: RepositoryOption[];
  onChange: (value: string) => void;
}) {
  return <SearchSelect label={label} value={value} onChange={onChange} required disabled={!repositories.length}
    placeholder={repositories.length ? "Buscar repositorio…" : "Añade un repositorio primero"}
    options={repositories.map(repository => ({ value: repository.name, label: repository.display_name || repository.name, description: repository.url, keywords: repository.name }))} />;
}

function ForgeRepositoryList({
  repositories,
  selected,
  onChange,
}: {
  repositories: ForgeRepository[];
  selected: ForgeRepository[];
  onChange: (repositories: ForgeRepository[]) => void;
}) {
  const [query, setQuery] = useState("");
  if (!repositories.length) return null;
  const selectedIds = new Set(selected.map((repository) => repository.id));
  const matches = repositories.filter((repository) => `${repository.display_name ?? ""} ${repository.full_name ?? ""} ${repository.project_key ?? ""} ${repository.slug ?? ""} ${repository.name}`.toLocaleLowerCase().includes(query.toLocaleLowerCase()));
  const matchingIds = new Set(matches.map(repository => repository.id));
  const selectedMatches = matches.filter(repository => selectedIds.has(repository.id)).length;
  return (
    <div>
    <SearchField aria-label="Buscar repositorios accesibles" placeholder="Buscar por nombre o proyecto…" value={query} onChange={setQuery} />
    <div className="forge-selection-toolbar">
      <p className="help-text" role="status">{selected.length} seleccionados de {repositories.length} · {matches.length} resultados</p>
      <div className="forge-selection-actions">
        <button type="button" className="button secondary" disabled={!matches.length || selectedMatches === matches.length}
          onClick={() => onChange([...selected, ...matches.filter(repository => !selectedIds.has(repository.id))])}>Seleccionar resultados ({matches.length})</button>
        <button type="button" className="button secondary" disabled={!selectedMatches}
          onClick={() => onChange(selected.filter(repository => !matchingIds.has(repository.id)))}>Quitar selección de resultados</button>
        <button type="button" className="button ghost" disabled={!selected.length} onClick={() => onChange([])}>Quitar toda la selección</button>
      </div>
    </div>
    <div className="forge-repository-list" aria-label="Repositorios accesibles">
      {matches.slice(0, 50).map((repository) => (
        <label className="forge-repository-option" key={repository.id}>
          <input
            type="checkbox"
            checked={selectedIds.has(repository.id)}
            onChange={event => onChange(event.target.checked ? [...selected, repository] : selected.filter(item => item.id !== repository.id))}
          />
          <span className="forge-repository-copy">
            <strong>{repository.full_name ?? `${repository.project_key}/${repository.slug}`}</strong>
            <small>{repository.default_branch} · {repository.private === "true" ? "Privado" : "Público"}</small>
          </span>
        </label>
      ))}
    </div>
    {!matches.length && <p className="help-text">No hay repositorios que coincidan con la búsqueda.</p>}
    {matches.length > 50 && <small>Se muestran los primeros 50 resultados. Las acciones de selección afectan a los {matches.length} resultados de la búsqueda, incluidos los que no se muestran.</small>}
    </div>
  );
}

function ManagedConfigurationPanel({ onCredentialChange }: { onCredentialChange: (name: string) => void }) {
  const [credentials, setCredentials] = useState<string[]>([]);
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [configuration, setConfiguration] = useState("");
  const [message, setMessage] = useState("");
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);

  const [opened, setOpened] = useState(false);

  async function reloadConfiguration() {
    setBusy(true);
    try {
      const result = await request<{ credentials: string[]; configuration: object; restart_required: boolean; activation_required?: boolean; revision: number }>("/api/setup/configuration");
      setCredentials(result.credentials);
      setConfiguration(JSON.stringify(result.configuration, null, 2));
      setPending(result.activation_required ?? result.restart_required);
      setRevision(result.revision);
    } catch (reason) { setMessage((reason as Error).message); }
    finally { setBusy(false); }
  }
  useEffect(() => { if (opened) void reloadConfiguration(); }, [opened]);

  async function saveCredential(credential: string, replacement: string | null) {
    setBusy(true);
    try {
      const result = await request<{ credentials: string[]; revision: number }>(`/api/setup/credentials/${encodeURIComponent(credential)}`, { value: replacement }, "PUT");
      setCredentials(result.credentials);
      setName(""); setValue(""); setPending(true);
      setMessage("Credencial actualizada. Usa Aplicar cambios para activarla. Recarga los ajustes avanzados antes de editarlos.");
      onCredentialChange(credential);
    } catch (reason) { setMessage((reason as Error).message); }
    finally { setBusy(false); }
  }

  async function saveConfiguration() {
    setBusy(true);
    try {
      await request("/api/setup/configuration", JSON.parse(configuration), "PUT", { "If-Match": String(revision) });
      window.location.reload();
    } catch (reason) { setMessage((reason as Error).message); }
    finally { setBusy(false); }
  }

  return <details className="provider-panel" onToggle={(event) => { if (event.currentTarget.open) setOpened(true); }}>
    <summary>Credenciales y configuración avanzada</summary>
    {pending && <Notice kind="success">Hay cambios guardados pendientes de aplicar.</Notice>}
    <p>Los valores se cifran en la base de datos y no se muestran al consultarlos. Usa las referencias de entorno de tu configuración.</p>
    <div className="field-grid">
      <TextField label="Nombre de credencial" value={name} onChange={setName} placeholder="OPENAI_API_KEY" />
      <TextField label="Valor nuevo" value={value} onChange={setValue} type="password" />
    </div>
    <button className="button" disabled={busy || !name || !value} onClick={() => saveCredential(name, value)}>Guardar credencial</button>
    <ul>{credentials.map((credential) => <li key={credential}><code>{credential}</code>{" "}
      <button className="button ghost" disabled={busy} onClick={() => saveCredential(credential, null)}>Eliminar</button></li>)}</ul>
    <details><summary>Ajustes avanzados</summary>
      <p>Repositorios, agentes, workflows, runtime y referencias externas. No incluyas valores secretos; guárdalos como credenciales. Guardar reemplaza los ajustes del producto y recarga el formulario; la activación requiere reinicio.</p>
      <button className="button ghost" disabled={busy} onClick={reloadConfiguration}>Recargar ajustes (descarta la edición avanzada)</button>
      <label>Configuración JSON<textarea aria-label="Configuración JSON" rows={14} value={configuration} onChange={(event) => setConfiguration(event.target.value)} style={{ width: "100%", fontFamily: "monospace" }} /></label>
      <button className="button" disabled={busy} onClick={saveConfiguration}>Guardar configuración avanzada</button>
    </details>
    {message && <p role="status">{message}</p>}
    <button className="button ghost" onClick={async () => { await request("/api/admin/logout", {}); window.location.href = "/admin/login"; }}>Cerrar sesión administrativa</button>
  </details>;
}

export function Setup() {
  const [trackerProjects, setTrackerProjects] = useState({jira: [] as {id: string; name: string}[], linear: [] as {id: string; name: string}[], teams: [] as {id: string; name: string}[]});
  const [applying, setApplying] = useState<string | null>(null);
  const [activationMessage, setActivationMessage] = useState("");
  const [options, setOptions] = useState<Options | null>(null);
  const [repositories, setRepositories] = useState<RepositoryOption[]>([]);
  const [forgeRepositories, setForgeRepositories] = useState({
    github: [] as ForgeRepository[],
    bitbucket: [] as ForgeRepository[],
  });
  const [repositoryDraft, setRepositoryDraft] = useState<RepositoryDraft>(emptyRepositoryDraft);
  const [editingRepository, setEditingRepository] = useState<string | null>(null);
  const [repositoryEditorOpen, setRepositoryEditorOpen] = useState(false);
  const [repositoryVerified, setRepositoryVerified] = useState(false);
  const [repositoryMessage, setRepositoryMessage] = useState("");
  const [form, setForm] = useState<Form>(initialForm);
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [cliMessage, setCliMessage] = useState("");
  const [checks, setChecks] = useState<Record<Provider, string>>({
    jira: "",
    bitbucket: "",
    linear: "",
    github: "",
  });
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  const [savedRevision, setSavedRevision] = useState(0);
  const [repositorySearch, setRepositorySearch] = useState("");
  const feedback = useRef<HTMLDivElement>(null);
  const enabledCount = [form.jiraEnabled, form.bitbucketEnabled, form.linearEnabled, form.githubEnabled].filter(Boolean).length;

  useEffect(() => {
    if (error || saved) {
      feedback.current?.scrollIntoView({ block: "center", behavior: "smooth" });
      feedback.current?.focus({ preventScroll: true });
    }
  }, [error, saved]);

  const update = <K extends keyof Form>(key: K, value: Form[K]) => {
    setSaved("");
    setError("");
    setForm((current) => ({ ...current, [key]: value }));
    if (["codexProvider", "codexBaseUrl", "codexModel", "azureOpenAiKey", "apiKey", "backend", "claudeBaseUrl", "claudeModel"].includes(String(key))) {
      setForm((current) => ({ ...current, cliAuthenticated: false }));
      setCliMessage("");
    }
    if (key === "backend" || key === "codexProvider") setForm((current) => ({ ...current, apiKey: "", codexModel: "" }));
    if (["jiraBaseUrl", "jiraToken"].includes(String(key)))
      { setChecks((current) => ({ ...current, jira: "" })); setTrackerProjects((current) => ({...current, jira: []})); }
    if (["bitbucketBaseUrl", "bitbucketUsername", "bitbucketToken"].includes(String(key)))
      setChecks((current) => ({ ...current, bitbucket: "" }));
    if (["linearEndpoint", "linearToken"].includes(String(key)))
      { setChecks((current) => ({ ...current, linear: "" })); setTrackerProjects((current) => ({...current, linear: [], teams: []})); }
    if (["githubApiUrl", "githubToken"].includes(String(key)))
      setChecks((current) => ({ ...current, github: "" }));
  };

  useEffect(() => {
    request<Options>("/api/setup/options")
      .then((data) => {
        setOptions(data);
        if (data.credential_storage === "database") {
          void request<{instance: string; state: string; message: string}>("/api/setup/activation").then((activation) => {
            if (activation.state === "waiting" || activation.state === "applying") {
              setApplying(activation.instance); setActivationMessage(activation.message); setBusy(true);
            } else if (activation.state === "failed") setError(activation.message);
          }).catch(() => { /* Older servers can still display saved configuration. */ });
        }
        if (data.config_exists) {
          setStep(3);
          setChecks({jira: data.jira.enabled ? "Conexión guardada. Puedes volver a probarla si lo necesitas." : "", bitbucket: data.bitbucket.enabled ? "Conexión guardada. Puedes actualizar el catálogo si lo necesitas." : "", linear: data.linear.enabled ? "Conexión guardada. Puedes volver a probarla si lo necesitas." : "", github: data.github.enabled ? "Conexión guardada. Puedes actualizar el catálogo si lo necesitas." : ""});
        }
        const githubAvailable = data.github.available_repositories.length
          ? data.github.available_repositories
          : data.github.repositories;
        const bitbucketAvailable = data.bitbucket.available_repositories.length
          ? data.bitbucket.available_repositories
          : data.bitbucket.repositories;
        const storedForgeOptions = [
          ...githubAvailable.map((repository) => forgeCatalogOption("github", repository)),
          ...bitbucketAvailable.map((repository) => forgeCatalogOption("bitbucket", repository)),
        ];
        setRepositories([...new Map(
          [...data.repositories, ...storedForgeOptions].map((repository) => [repository.name, repository]),
        ).values()]);
        setForgeRepositories({
          github: githubAvailable,
          bitbucket: bitbucketAvailable,
        });
        setForm((current) => ({
          ...current,
          backend: data.selected_cli,
          claudeBaseUrl: data.claude_code?.base_url ?? "https://api.anthropic.com",
          claudeModel: data.claude_code?.model ?? "",
          codexProvider: data.codex_cli.provider,
          codexBaseUrl: data.codex_cli.base_url,
          codexModel: data.codex_cli.model,
          workspaceRoot: data.workspace_root,
          repositoryName: data.repository.name,
          jiraEnabled: data.jira.enabled,
          bitbucketEnabled: data.bitbucket.enabled,
          linearEnabled: data.linear.enabled,
          githubEnabled: data.github.enabled,
          jiraBaseUrl: data.jira.base_url,
          jiraJql: data.jira.jql,
          jiraJqlMode: data.jira.jql_mode ?? "custom",
          cliAuthenticated: data.config_exists,
          jiraReadyLabel: data.jira.ready_label,
          jiraInterval: data.jira.poll_interval_seconds,
          jiraBindings: data.jira.bindings?.length ? data.jira.bindings : [{ project_key: data.jira.project_key, component: "", repository: data.jira.repository || data.repository.name }],
          jiraTypeBranches: data.jira.base_branch_rules || [],
          bitbucketBaseUrl: data.bitbucket.base_url,
          bitbucketInterval: data.bitbucket.poll_interval_seconds,
          linearEndpoint: data.linear.endpoint,
          linearTeamId: data.linear.team_id,
          linearProjectId: data.linear.project_id,
          linearRepositoryName: data.linear.repository || data.repository.name,
          linearReadyLabel: data.linear.ready_label,
          linearInterval: data.linear.poll_interval_seconds,
          githubApiUrl: data.github.api_url,
          githubOwner: data.github.owner,
          githubRepository: data.github.repository,
          githubRepositories: data.github.repositories,
          bitbucketRepositories: data.bitbucket.repositories,
          githubInterval: data.github.poll_interval_seconds,
        }));
      })
      .catch((reason: Error) => setError(reason.message));
  }, []);

  const selectedCliAvailable = useMemo(
    () => options?.credential_storage === "database" && options.runtime_backend !== "local" || (options?.cli[form.backend].installed ?? false),
    [options, form.backend],
  );

  const missing: { step: number; message: string }[] = [];
  if (!form.cliAuthenticated) missing.push({ step: 0, message: "Verificar el CLI y su autenticación" });
  if (!enabledCount) missing.push({ step: 1, message: "Seleccionar al menos una tecnología" });
  for (const [provider, enabled, title] of [
    ["jira", form.jiraEnabled, "Jira"], ["bitbucket", form.bitbucketEnabled, "Bitbucket"],
    ["linear", form.linearEnabled, "Linear"], ["github", form.githubEnabled, "GitHub"],
  ] as const) {
    if (enabled && !checks[provider]) missing.push({ step: 2, message: `Probar la conexión ${title}` });
  }
  if (form.jiraEnabled) {
    if (!form.jiraBindings.length || form.jiraBindings.some((row) => !row.project_key.trim() || !repositories.some((repo) => repo.name === row.repository)))
      missing.push({ step: 3, message: "Completar proyecto y repositorio de cada asociación Jira" });
    if ((form.jiraJqlMode === "custom" && !form.jiraJql.trim()) || !form.jiraReadyLabel.trim() || form.jiraInterval < 5)
      missing.push({ step: 3, message: "Completar JQL, etiqueta e intervalo Jira (mínimo 5 segundos)" });
  }
  if (form.linearEnabled && (!form.linearTeamId.trim() || !repositories.some((repo) => repo.name === form.linearRepositoryName))) missing.push({ step: 3, message: "Completar equipo y repositorio Linear" });
  if (form.githubEnabled && !form.githubRepositories.length) missing.push({ step: 2, message: "Seleccionar repositorios GitHub" });
  if (form.bitbucketEnabled && !form.bitbucketRepositories.length) missing.push({ step: 2, message: "Seleccionar repositorios Bitbucket" });

  function updateJiraBinding(index: number, key: keyof JiraBinding, value: string) {
    update("jiraBindings", form.jiraBindings.map((row, position) => position === index ? { ...row, [key]: value } : row));
  }

  async function loadProjects(provider: "jira" | "linear") {
    setBusy(true); setError("");
    try {
      const result = await request<{projects: {id: string; name: string}[]; teams?: {id: string; name: string}[]}>("/api/setup/discover-projects", provider === "jira"
        ? {provider, base_url: form.jiraBaseUrl, token: form.jiraToken}
        : {provider, endpoint: form.linearEndpoint, token: form.linearToken});
      setTrackerProjects((current) => ({...current, [provider]: result.projects, ...(result.teams ? {teams: result.teams} : {})}));
    } catch (reason) { setError((reason as Error).message); }
    finally { setBusy(false); }
  }

  async function applyConfiguration() {
    setBusy(true); setError("");
    try {
      const result = await request<{instance: string; message: string}>("/api/setup/apply", {});
      setActivationMessage(result.message);
      setApplying(result.instance);
    } catch (reason) { setError((reason as Error).message); setBusy(false); }
  }

  useEffect(() => {
    if (!applying) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await request<{instance: string; state: string; message: string}>("/api/setup/activation");
        if (stopped) return;
        setActivationMessage(result.message);
        if (result.state === "failed") { setApplying(null); setBusy(false); setError(result.message); return; }
        if (result.instance && result.instance !== applying && !stopped) { window.location.href = "/"; return; }
      } catch { if (!stopped) setActivationMessage("No se pudo consultar el estado. Reintentando; la solicitud de activación se conserva."); }
      if (stopped) return;
      timer = setTimeout(poll, 1000);
    }
    timer = setTimeout(poll, 1000);
    return () => { stopped = true; clearTimeout(timer); };
  }, [applying]);

  async function checkCli() {
    setBusy(true);
    setError("");
    setCliMessage("");
    update("cliAuthenticated", false);
    try {
      const result = await request<{
        installed: boolean;
        authenticated: boolean;
        version?: string;
        message: string;
      }>("/api/setup/check-cli", {
        backend: form.backend,
        codex_provider: form.codexProvider,
        codex_base_url: form.codexBaseUrl,
        codex_model: form.codexModel,
        azure_openai_api_key: form.azureOpenAiKey,
        api_key: form.apiKey,
        claude_base_url: form.claudeBaseUrl,
        claude_model: form.claudeModel,
      });
      setCliMessage(
        `${result.message}${result.version ? ` ${result.version}` : ""}`,
      );
      update("cliAuthenticated", result.authenticated);
      if (!result.authenticated) setError(result.message);
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function checkProvider(provider: Provider) {
    if (provider === "github" || provider === "bitbucket") {
      await discoverForgeRepositories(provider);
      return;
    }
    setBusy(true);
    setError("");
    setChecks((current) => ({ ...current, [provider]: "" }));
    const body = provider === "jira"
      ? { provider, base_url: form.jiraBaseUrl, token: form.jiraToken }
      : provider === "linear"
          ? { provider, endpoint: form.linearEndpoint, token: form.linearToken }
          : {};
    try {
      const result = await request<{ message: string }>(
        "/api/setup/check-integration",
        body,
      );
      setChecks((current) => ({ ...current, [provider]: result.message }));
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function discoverForgeRepositories(provider: "github" | "bitbucket") {
    setBusy(true);
    setError("");
    setChecks((current) => ({ ...current, [provider]: "" }));
    try {
      const result = await request<{
        message: string;
        repositories: ForgeRepository[];
      }>("/api/setup/discover-repositories", provider === "github"
        ? {
            provider,
            api_url: form.githubApiUrl,
            token: form.githubToken,
          }
        : {
            provider,
            base_url: form.bitbucketBaseUrl,
            username: form.bitbucketUsername,
            token: form.bitbucketToken,
          });
      setForgeRepositories((current) => ({ ...current, [provider]: result.repositories }));
      const remoteOptions = result.repositories.map((repository) => forgeCatalogOption(provider, repository));
      setRepositories((current) => [...new Map(
        [...current, ...remoteOptions].map((repository) => [repository.name, repository]),
      ).values()]);
      setForm(current => {
        const key = provider === "github" ? "githubRepositories" : "bitbucketRepositories";
        const previousIds = new Set(current[key].map(repository => repository.id));
        return {...current, [key]: result.repositories.filter(repository => previousIds.has(repository.id))};
      });
      setChecks((current) => ({ ...current, [provider]: result.message }));
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function editRepository(repository?: RepositoryOption) {
    setEditingRepository(repository?.name ?? null);
    setRepositoryEditorOpen(true);
    setRepositoryVerified(false);
    setRepositoryMessage("");
    setRepositoryDraft(
      repository
        ? {
            name: repository.name,
            local_path: repository.local_path,
            url: repository.url,
            base_branch: repository.base_branch,
            git_username: "",
            git_token: "",
          }
        : emptyRepositoryDraft(),
    );
  }

  async function checkRepositoryDraft() {
    setBusy(true);
    setError("");
    setRepositoryVerified(false);
    setRepositoryMessage("");
    try {
      const result = await request<{ message: string }>(
        "/api/setup/check-repository",
        {
          url: repositoryDraft.url,
          username: repositoryDraft.git_username,
          token: repositoryDraft.git_token,
          repository_name: editingRepository ?? repositoryDraft.name,
        },
      );
      setRepositoryVerified(true);
      setRepositoryMessage(result.message);
    } catch (reason) {
      setRepositoryMessage((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function saveRepository() {
    if (!repositoryVerified) {
      setRepositoryMessage("Comprueba primero el acceso al remoto Git.");
      return;
    }
    setBusy(true);
    setRepositoryMessage("");
    try {
      const result = await request<{
        repository: RepositoryOption;
        message: string;
      }>(
        "/api/setup/repositories",
        { ...repositoryDraft, verified: true, workspace_root: form.workspaceRoot },
        "PUT",
      );
      setRepositories((current) => {
        const next = current.filter((item) => item.name !== result.repository.name);
        next.push(result.repository);
        return next.sort((left, right) => left.name.localeCompare(right.name));
      });
      setForm((current) => ({
        ...current,
        repositoryName: repositories.some((item) => item.name === current.repositoryName)
          ? current.repositoryName
          : result.repository.name,
        linearRepositoryName: repositories.some((item) => item.name === current.linearRepositoryName)
          ? current.linearRepositoryName
          : result.repository.name,
      }));
      setRepositoryMessage(result.message);
      setRepositoryDraft(emptyRepositoryDraft());
      setEditingRepository(null);
      setRepositoryEditorOpen(false);
      setRepositoryVerified(false);
    } catch (reason) {
      setRepositoryMessage((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function deleteRepository(name: string) {
    if (!window.confirm(`¿Eliminar la configuración de ${name}? Se conservarán los informes y sus prompts.`))
      return;
    setBusy(true);
    setRepositoryMessage("");
    try {
      const result = await request<{ message: string }>(
        `/api/setup/repositories/${encodeURIComponent(name)}`,
        undefined,
        "DELETE",
      );
      const next = repositories.filter((repository) => repository.name !== name);
      setRepositories(next);
      const fallback = next[0]?.name ?? "";
      setForm((current) => ({
        ...current,
        repositoryName: current.repositoryName === name ? fallback : current.repositoryName,
        linearRepositoryName: current.linearRepositoryName === name ? fallback : current.linearRepositoryName,
      }));
      if (editingRepository === name) {
        setRepositoryDraft(emptyRepositoryDraft());
        setEditingRepository(null);
        setRepositoryEditorOpen(false);
      }
      setRepositoryMessage(result.message);
    } catch (reason) {
      setRepositoryMessage((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (missing.length) {
      setError("Falta completar: " + missing.map((item) => `paso ${item.step + 1}, ${item.message}`).join("; "));
      return;
    }
    setBusy(true);
    setError("");
    setSaved("");
    const body = {
      backend: form.backend,
      codex_provider: form.codexProvider,
      codex_base_url: form.codexBaseUrl,
      codex_model: form.codexModel,
      azure_openai_api_key: form.azureOpenAiKey,
      api_key: form.apiKey,
      claude_base_url: form.claudeBaseUrl,
      claude_model: form.claudeModel,
      jira_bindings: form.jiraBindings,
      jira_base_branch_rules: form.jiraTypeBranches,
      cli_authenticated: form.cliAuthenticated,
      jira_enabled: form.jiraEnabled,
      jira_verified: Boolean(checks.jira),
      jira_base_url: form.jiraBaseUrl,
      jira_token: form.jiraToken,
      jira_jql: form.jiraJql,
      jira_jql_mode: form.jiraJqlMode,
      jira_ready_label: form.jiraReadyLabel,
      jira_poll_interval_seconds: form.jiraInterval,
      repository_name: repositories[0]?.name ?? "",
      repositories_managed: true,
      workspace_root: form.workspaceRoot,
      bitbucket_enabled: form.bitbucketEnabled,
      bitbucket_verified: Boolean(checks.bitbucket),
      bitbucket_base_url: form.bitbucketBaseUrl,
      bitbucket_username: form.bitbucketUsername,
      bitbucket_token: form.bitbucketToken,
      bitbucket_poll_interval_seconds: form.bitbucketInterval,
      bitbucket_repositories: form.bitbucketRepositories,
      bitbucket_available_repositories: forgeRepositories.bitbucket,
      linear_enabled: form.linearEnabled,
      linear_verified: Boolean(checks.linear),
      linear_endpoint: form.linearEndpoint,
      linear_token: form.linearToken,
      linear_team_id: form.linearTeamId,
      linear_project_id: form.linearProjectId,
      linear_repository_name: form.linearRepositoryName,
      linear_ready_label: form.linearReadyLabel,
      linear_poll_interval_seconds: form.linearInterval,
      github_enabled: form.githubEnabled,
      github_verified: Boolean(checks.github),
      github_api_url: form.githubApiUrl,
      github_token: form.githubToken,
      github_owner: form.githubRepositories[0]?.owner ?? form.githubOwner,
      github_repository: form.githubRepositories[0]?.name ?? form.githubRepository,
      github_repository_name: form.githubRepositories[0]
        ? forgeCatalogName("github", form.githubRepositories[0])
        : repositories[0]?.name ?? "",
      github_poll_interval_seconds: form.githubInterval,
      github_repositories: form.githubRepositories,
      github_available_repositories: forgeRepositories.github,
      repository_verified: true,
    };
    try {
      const result = await request<{
        message: string;
        next_command?: string | null;
        restart_required: boolean;
      }>("/api/setup/save", body);
      setSaved(
        result.message,
      );
      setSavedRevision((revision) => revision + 1);
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (!options && error)
    return (
      <main className="main">
        <h1>Configuración no disponible</h1>
        <Notice kind="error">{error}</Notice>
        <a className="button secondary" href="/setup">Volver a intentar</a>
      </main>
    );

  if (!options)
    return (
      <main className="loading">
        <LoaderCircle className="spin" /> Preparando configuración
      </main>
    );

  return (
    <div className="shell">
      <div className="setup-heading">
        <div>
          <p className="eyebrow">WORKSPACE / CONFIGURACIÓN</p>
          <h1>{options.config_exists ? "Configuración de Frog" : "Conecta tu espacio de trabajo"}<span className="heading-accent">.</span></h1>
          <p>{options.config_exists ? "Edita la sección que necesites. Las conexiones guardadas se conservan." : "Elige un agente, conecta tus herramientas y asigna los proyectos a sus repositorios."}</p>
        </div>
        <span className="config-file">
          <span className="status-dot" />
          {options.config_exists ? "Configuración existente" : "Nueva instalación"}
        </span>
      </div>
      <div className="layout">
        <aside className="sidebar">
          <p className="eyebrow">{options.config_exists ? "SECCIONES DE CONFIGURACIÓN" : "TU CONFIGURACIÓN, EN 4 PASOS"}</p>
          <nav aria-label="Pasos de configuración">
            {steps.map((item, index) => {
              const Icon = item.icon;
              return (
                <button
                  className={`step-link ${step === index ? "active" : ""} ${step > index ? "complete" : ""}`}
                  key={item.title}
                  aria-current={step === index ? "step" : undefined}
                  aria-label={`Paso ${index + 1}: ${item.title}`}
                  onClick={() => setStep(index)}
                >
                  <span className="step-icon">
                    {step > index ? <Check size={16} /> : <Icon size={16} />}
                  </span>
                  <span>
                    <strong>{item.title}</strong>
                    <small>{item.subtitle}</small>
                  </span>
                  <span className="step-number">0{index + 1}</span>
                </button>
              );
            })}
          </nav>
          <div className="sidebar-note">
            <ShieldCheck size={16} />
            <span>
              {options.credential_storage === "database" ? "Credenciales cifradas. Guarda tus cambios y aplícalos desde esta pantalla." : <>Los secretos se guardan localmente en <code>.env</code>, fuera del control de versiones.</>}
            </span>
          </div>
        </aside>

        <main className="main">
          <div className="page-heading">
            <div>
              <p className="eyebrow">PASO 0{step + 1} / 04</p>
              <h2 className="step-title">
                {
                  [
                    "Elige tu CLI",
                    "Selecciona tecnologías",
                    "Conecta servicios",
                    "Define el alcance",
                  ][step]
                }
              </h2>
              <p>
                {
                  [
                    "Elige el CLI y el proveedor de modelos que ejecutará las tareas.",
                    "Combina un tablero de trabajo con una forge para revisar pull requests.",
                    "Usa los endpoints de tu empresa o los servicios públicos; las URLs se pueden cambiar.",
                    "Define qué tareas y repositorios atender, y guarda la configuración local.",
                  ][step]
                }
              </p>
            </div>
            <div className="step-count">
              {String(step + 1).padStart(2, "0")} <i>/ 04</i>
            </div>
          </div>


          {step === 0 && (
            <section className="content-section">
              <div className="section-title">
                <div>
                  <h2>Backend de agente</h2>
                  <p>
                    Usaremos el mismo CLI para todos los roles en esta
                    configuración.
                  </p>
                </div>
                <span className="section-tag">1 seleccionado</span>
              </div>
              <div className="choice-grid">
                {(
                  [
                    ["codex_cli", "Codex CLI", "codex", "OpenAI"],
                    ["claude_code", "Claude Code", "claude", "Anthropic"],
                  ] as const
                ).map(([id, name, command, vendor]) => (
                  <button
                    key={id}
                    className={`choice ${form.backend === id ? "selected" : ""}`}
                    onClick={() => {
                      update("backend", id);
                      update("cliAuthenticated", false);
                      setCliMessage("");
                    }}
                  >
                    <span className="choice-radio">
                      {form.backend === id && <span />}
                    </span>
                    <span className="choice-icon">
                      <Code2 size={18} />
                    </span>
                    <span className="choice-copy">
                      <strong>{name}</strong>
                      <small>
                        {vendor} · <code>{command}</code>
                      </small>
                    </span>
                    <span
                      className={`availability ${options.cli[id].installed ? "ready" : "missing"}`}
                    >
                      {options.credential_storage === "database" && options.runtime_backend !== "local" ? "En runner remoto" : options.cli[id].installed ? "Instalado" : "No detectado"}
                    </span>
                  </button>
                ))}
              </div>
              {form.backend === "codex_cli" && (
                <>
                  <div className="section-title">
                    <div>
                      <h2>Proveedor de modelos</h2>
                      <p>Elige dónde está desplegado el modelo de Codex.</p>
                    </div>
                  </div>
                  <div className="choice-grid">
                    {(["openai", "azure"] as const).map((provider) => (
                      <button
                        key={provider}
                        className={`choice ${form.codexProvider === provider ? "selected" : ""}`}
                        onClick={() => update("codexProvider", provider)}
                      >
                        <span className="choice-radio">
                          {form.codexProvider === provider && <span />}
                        </span>
                        <span className="choice-copy">
                          <strong>{provider === "azure" ? "Azure OpenAI" : "OpenAI API"}</strong>
                          <small>{provider === "azure" ? "Deployment y API key de Azure" : options.runtime_backend === "local" ? "Sesión del Codex CLI o API key" : "API key de OpenAI"}</small>
                        </span>
                      </button>
                    ))}
                  </div>
                  {form.codexProvider === "azure" && (
                    <div className="provider-panel">
                      <div className="field-grid">
                        <TextField
                          label="Endpoint de Azure OpenAI"
                          value={form.codexBaseUrl}
                          onChange={(value) => update("codexBaseUrl", value)}
                          placeholder="https://recurso.openai.azure.com/"
                          required
                          hint="Usa la URL del recurso; Frog añade /openai/v1 para Codex."
                        />
                        <TextField
                          label="Deployment"
                          value={form.codexModel}
                          onChange={(value) => update("codexModel", value)}
                          placeholder="nombre-del-deployment"
                          required
                        />
                        <TextField
                          label="API key de Azure OpenAI"
                          value={form.azureOpenAiKey}
                          onChange={(value) => update("azureOpenAiKey", value)}
                          type="password"
                          placeholder={options.codex_cli.azure_credentials_configured ? "Clave local disponible; opcional" : "Pega la API key de Azure"}
                          required={!options.codex_cli.azure_credentials_configured}
                          hint={options.credential_storage === "database" ? "Se cifra en la base de datos; el runner recibe solo la clave necesaria." : "Se guarda en .env y solo se inyecta al proceso Codex del runner."}
                        />
                      </div>
                    </div>
                  )}
                </>
              )}
              {form.backend === "claude_code" && <TextField label="Endpoint de Claude Code" value={form.claudeBaseUrl}
                onChange={(value) => update("claudeBaseUrl", value)} placeholder="https://api.anthropic.com"
                hint="URL base de una API compatible con Anthropic. Admite la ruta de tu gateway; no incluyas credenciales ni /v1/messages." required />}
              {form.backend === "claude_code" && <TextField label="Modelo de Claude Code (opcional)" value={form.claudeModel}
                onChange={(value) => update("claudeModel", value)} placeholder="Modelo o alias del gateway"
                hint="Si indicas un modelo, Probar CLI envía una petición pequeña a /v1/messages (puede consumir cuota). Si lo dejas vacío, consulta /v1/models." />}
              {(options.credential_storage === "database" || form.backend === "claude_code") && !(form.backend === "codex_cli" && form.codexProvider === "azure") && <TextField
                label={form.backend === "codex_cli" ? "API key de OpenAI" : "API key de Anthropic / gateway"}
                value={form.apiKey} onChange={(value) => update("apiKey", value)} type="password"
                placeholder={options.model_credentials?.[form.backend] ? "Credencial guardada; deja vacío para conservarla" : options.runtime_backend === "local" && (form.backend === "codex_cli" || !form.claudeBaseUrl || form.claudeBaseUrl === "https://api.anthropic.com") ? "Opcional con una sesión local del CLI" : "Introduce la API key"}
                hint={options.credential_storage === "database" ? "Se guarda cifrada al terminar el asistente y no se vuelve a mostrar." : "Se conserva en el .env local al guardar. Déjala vacía para usar la autenticación ya configurada."}
              />}
              {form.backend === "codex_cli" && form.codexProvider === "openai" && <TextField
                label="Modelo de OpenAI (opcional)" value={form.codexModel} onChange={(value) => update("codexModel", value)}
                placeholder="Identificador del modelo; vacío usa el predeterminado del CLI"
              />}
              <div className="verify-row">
                <div>
                  <strong>{form.codexProvider === "azure" && form.backend === "codex_cli" ? "Probar Azure OpenAI" : "Comprobar sesión"}</strong>
                  <span>
                    {form.codexProvider === "azure" && form.backend === "codex_cli"
                      ? "Realiza una petición corta al deployment con la API key configurada."
                      : "Verifica instalación y autenticación con el CLI elegido."}
                  </span>
                </div>
                <button
                  className="button secondary"
                  onClick={checkCli}
                  disabled={
                    busy ||
                    !selectedCliAvailable ||
                    (form.backend === "codex_cli" && form.codexProvider === "azure" &&
                      (!form.codexBaseUrl || !form.codexModel ||
                        (!form.azureOpenAiKey && !options.codex_cli.azure_credentials_configured)))
                  }
                >
                  {busy ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : (
                    <ShieldCheck size={16} />
                  )}
                  Probar CLI
                </button>
              </div>
              {cliMessage && (
                <Notice kind={form.cliAuthenticated ? "success" : "error"}>
                  {cliMessage}
                </Notice>
              )}
            </section>
          )}

          {step === 1 && (
            <section className="content-section">
              <div className="section-title">
                <div>
                  <h2>Fuentes y forges</h2>
                  <p>
                    Elige qué conexiones quieres activar en esta instalación.
                  </p>
                </div>
                <span className="section-tag">{enabledCount} activas</span>
              </div>
              <div className="integration-list">
                <IntegrationRow
                  icon={<IntegrationLogo provider="jira" />}
                  title="Jira"
                  category="Tablero"
                  description="Tareas listas mediante JQL y etiqueta de activación."
                  enabled={form.jiraEnabled}
                  onChange={(value) => update("jiraEnabled", value)}
                  badge="Polling disponible"
                />
                <IntegrationRow
                  icon={<IntegrationLogo provider="bitbucket" />}
                  title="Bitbucket Data Center"
                  category="Pull requests"
                  description="Revisión asignada al usuario autenticado en Bitbucket."
                  enabled={form.bitbucketEnabled}
                  onChange={(value) => update("bitbucketEnabled", value)}
                  badge="Polling disponible"
                />
                <IntegrationRow
                  icon={<IntegrationLogo provider="linear" />}
                  title="Linear"
                  category="Tablero"
                  description="Issues con la etiqueta de activación en el team configurado."
                  enabled={form.linearEnabled}
                  onChange={(value) => update("linearEnabled", value)}
                  badge="Polling disponible"
                />
                <IntegrationRow
                  icon={<IntegrationLogo provider="github" />}
                  title="GitHub"
                  category="Pull requests"
                  description="Revisa PRs abiertas con una solicitud para tu usuario."
                  enabled={form.githubEnabled}
                  onChange={(value) => update("githubEnabled", value)}
                  badge="Polling disponible"
                />
              </div>
              <div className="inline-note">
                <CircleHelp size={16} />
                <span>
                  Las conexiones seleccionadas se iniciarán al arrancar el servidor.
                </span>
              </div>
            </section>
          )}

          {step === 2 && (
            <section className="content-section">
              <div className="section-title">
                <div>
                  <h2>Credenciales y endpoints</h2>
                  <p>
                    Prueba cada conexión antes de guardarla. Puedes usar
                    instalaciones privadas.
                  </p>
                </div>
                <span className="section-tag">{enabledCount} conexiones</span>
              </div>
              {form.jiraEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon jira"><IntegrationLogo provider="jira" /></div>
                    <div>
                      <strong>Jira</strong>
                      <span>URL del sitio y token de API</span>
                    </div>
                  </div>
                  <div className="field-grid">
                    <TextField
                      label="URL del sitio Jira"
                      value={form.jiraBaseUrl}
                      onChange={(value) => update("jiraBaseUrl", value)}
                      placeholder="https://empresa.atlassian.net"
                      required
                      hint="Para Jira Data Center, incluye su ruta base si aplica."
                    />
                    <TextField
                      label="Token de API"
                      value={form.jiraToken}
                      onChange={(value) => update("jiraToken", value)}
                      type="password"
                      placeholder={
                        options.jira.credentials_configured
                          ? "Credencial local disponible; opcional"
                          : "Pega el token; no se mostrará después"
                      }
                      hint={
                        options.jira.credentials_configured
                          ? "Se reutiliza el token local si dejas este campo vacío."
                          : undefined
                      }
                      required={!options.jira.credentials_configured}
                    />
                  </div>
                  <div className="provider-actions">
                    <span className="help-text">
                      El token solo se usa al probar la conexión y guardar.
                    </span>
                    <button
                      className="button secondary"
                      onClick={() => checkProvider("jira")}
                      disabled={
                        busy ||
                        (!form.jiraToken &&
                          !options.jira.credentials_configured)
                      }
                    >
                      <ShieldCheck size={16} />
                      Probar conexión
                    </button>
                  </div>
                  {checks.jira && <Notice kind="success">{checks.jira}</Notice>}
                </div>
              )}
              {form.bitbucketEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon bitbucket"><IntegrationLogo provider="bitbucket" /></div>
                    <div>
                      <strong>Bitbucket Data Center</strong>
                      <span>Servidor, usuario y token de acceso</span>
                    </div>
                  </div>
                  <div className="field-grid">
                    <TextField
                      label="URL base del servidor"
                      value={form.bitbucketBaseUrl}
                      onChange={(value) => update("bitbucketBaseUrl", value)}
                      placeholder="https://git.empresa.com/bitbucket"
                      required
                      hint="Acepta host y context path personalizados."
                    />
                    <TextField
                      label="Usuario"
                      value={form.bitbucketUsername}
                      onChange={(value) => update("bitbucketUsername", value)}
                      placeholder={
                        options.bitbucket.username_configured
                          ? "Credencial local disponible; opcional"
                          : "usuario de Bitbucket"
                      }
                      required={!options.bitbucket.username_configured}
                    />
                    <TextField
                      label="Token de acceso"
                      value={form.bitbucketToken}
                      onChange={(value) => update("bitbucketToken", value)}
                      type="password"
                      placeholder={
                        options.bitbucket.credentials_configured
                          ? "Credencial local disponible; opcional"
                          : "Pega el token; no se mostrará después"
                      }
                      required={!options.bitbucket.credentials_configured}
                    />
                  </div>
                  <div className="provider-actions">
                    <span className="help-text">
                      Lee los repositorios a los que tiene acceso esta cuenta.
                    </span>
                    <button
                      className="button secondary"
                      onClick={() => checkProvider("bitbucket")}
                      disabled={
                        busy ||
                        (!form.bitbucketToken &&
                          !options.bitbucket.credentials_configured) ||
                        (!form.bitbucketUsername &&
                          !options.bitbucket.username_configured)
                      }
                    >
                      <ShieldCheck size={16} />
                      Leer repositorios
                    </button>
                  </div>
                  {forgeRepositories.bitbucket.length > 0 && (
                    <>
                      <p className="help-text">Selecciona los repositorios cuyas PR se revisarán. Descubrir repositorios conserva tu selección y deja los nuevos sin marcar.</p>
                      <ForgeRepositoryList
                        repositories={forgeRepositories.bitbucket}
                        selected={form.bitbucketRepositories}
                        onChange={repositories => update("bitbucketRepositories", repositories)}
                      />
                    </>
                  )}
                  {checks.bitbucket && (
                    <Notice kind="success">{checks.bitbucket}</Notice>
                  )}
                </div>
              )}
              {form.linearEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon linear"><IntegrationLogo provider="linear" /></div>
                    <div>
                      <strong>Linear</strong>
                      <span>Workspace y credencial de API</span>
                    </div>
                  </div>
                  <div className="field-grid">
                    <TextField
                      label="Endpoint GraphQL"
                      value={form.linearEndpoint}
                      onChange={(value) => update("linearEndpoint", value)}
                      placeholder="https://api.linear.app/graphql"
                      required
                    />
                    <TextField
                      label="API key"
                      value={form.linearToken}
                      onChange={(value) => update("linearToken", value)}
                      type="password"
                      placeholder={options.linear.credentials_configured ? "Credencial local disponible; opcional" : "Pega la API key"}
                      required={!options.linear.credentials_configured}
                    />
                  </div>
                  <div className="provider-actions">
                    <span className="help-text">Se verifica la identidad autenticada en Linear.</span>
                    <button className="button secondary" onClick={() => checkProvider("linear")} disabled={busy || (!form.linearToken && !options.linear.credentials_configured)}>
                      <ShieldCheck size={16} /> Probar conexión
                    </button>
                  </div>
                  {checks.linear && <Notice kind="success">{checks.linear}</Notice>}
                </div>
              )}
              {form.githubEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon github"><IntegrationLogo provider="github" /></div>
                    <div>
                      <strong>GitHub</strong>
                      <span>API, repositorios accesibles y token</span>
                    </div>
                  </div>
                  <div className="field-grid">
                    <TextField label="URL base de la API" value={form.githubApiUrl} onChange={(value) => update("githubApiUrl", value)} placeholder="https://api.github.com" required hint="Para GitHub Enterprise, usa la raíz REST /api/v3." />
                    <TextField label="Personal access token" value={form.githubToken} onChange={(value) => update("githubToken", value)} type="password" placeholder={options.github.credentials_configured ? "Credencial local disponible; opcional" : "Permisos de lectura y escritura de PRs"} required={!options.github.credentials_configured} />
                  </div>
                  <div className="provider-actions">
                    <span className="help-text">Carga los repositorios accesibles con este token.</span>
                    <button className="button secondary" onClick={() => checkProvider("github")} disabled={busy || (!form.githubToken && !options.github.credentials_configured)}>
                      <ShieldCheck size={16} /> Leer repositorios
                    </button>
                  </div>
                  {forgeRepositories.github.length > 0 && (
                    <>
                      <p className="help-text">Selecciona los repositorios cuyas PR se revisarán. Descubrir repositorios conserva tu selección y deja los nuevos sin marcar.</p>
                      <ForgeRepositoryList
                        repositories={forgeRepositories.github}
                        selected={form.githubRepositories}
                        onChange={repositories => update("githubRepositories", repositories)}
                      />
                    </>
                  )}
                  {checks.github && <Notice kind="success">{checks.github}</Notice>}
                </div>
              )}
              {!enabledCount && (
                <div className="empty-state">
                  Activa al menos una tecnología en el paso anterior para
                  configurar su conexión.
                </div>
              )}
            </section>
          )}

          {step === 3 && (
            <section className="content-section">
              <div className="section-title">
                <div>
                  <h2>Proyectos y repositorios</h2>
                  <p>
                    Indica qué proyectos atender y qué repositorio corresponde a cada uno.
                  </p>
                </div>
                <span className="section-tag">Local</span>
              </div>
              {form.jiraEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon jira"><IntegrationLogo provider="jira" /></div>
                    <div>
                      <strong>Ámbito Jira</strong>
                      <span>
                        Las issues deben llevar la etiqueta configurada.
                      </span>
                    </div>
                  </div>
                  <button className="button secondary" disabled={busy} onClick={() => loadProjects("jira")}>Cargar proyectos de Jira</button>
                  <p className="help-text">Consulta los proyectos accesibles con tu conexión. Selecciona una sugerencia por nombre o introduce su clave.</p>
                  <p className="help-text">{form.jiraJqlMode === "projects" ? "La búsqueda de tickets se genera automáticamente con los proyectos asociados." : "Estás usando un filtro JQL personalizado. Puedes cambiar a búsqueda automática en las opciones avanzadas."}</p>
                  <div className="field-grid">
                    <TextField
                      label="Etiqueta lista para agente"
                      value={form.jiraReadyLabel}
                      onChange={(value) => update("jiraReadyLabel", value)}
                      placeholder="agent-ready"
                      required
                    />
                  </div>
                  <details className="provider-panel">
                    <summary>Filtro y frecuencia (avanzado)</summary>
                    <SearchSelect label="Tickets que buscar" value={form.jiraJqlMode} onChange={value => update("jiraJqlMode", value as Form["jiraJqlMode"])} options={[
                      {value: "projects", label: "Todos los proyectos asociados (automático)"},
                      {value: "custom", label: "Filtro JQL personalizado"},
                    ]} />
                    {form.jiraJqlMode === "projects" ? <p>Frog genera el filtro con los proyectos asociados. Solo procesará tickets con la etiqueta de activación. <code>{`project in (${[...new Set(form.jiraBindings.map((row) => row.project_key.trim()).filter(Boolean))].join(", ")})`}</code></p> : <TextField
                      label="Filtro JQL"
                      value={form.jiraJql}
                      onChange={(value) => update("jiraJql", value)}
                      placeholder="project = APP AND status = 'To Do'"
                      hint="JQL es la búsqueda de Jira. Ejemplo: project = APP AND issuetype = Bug. Conservamos los filtros personalizados existentes."
                      required
                    />}
                    <NumberField
                      label="Frecuencia de consulta"
                      value={form.jiraInterval}
                      min={5}
                      onChange={(value) => update("jiraInterval", value)}
                    />
                  </details>
                  <h3>Asociaciones de Jira a repositorios</h3>
                  <p className="help-text">Añade varios proyectos. Para varios repositorios en un mismo proyecto, asigna un componente distinto a cada uno; la issue debe tener exactamente ese componente.</p>
                  <div className="jira-binding-list">
                    {form.jiraBindings.map((binding, index) => <details className="repository-editor" key={index} open={!options.config_exists || !binding.project_key || !binding.repository}>
                      <summary><strong>{binding.project_key || "Nuevo proyecto"}{binding.component ? ` / ${binding.component}` : ""}</strong>{" → "}{repositories.find((repository) => repository.name === binding.repository)?.display_name ?? (binding.repository || "Selecciona un repositorio")}</summary>
                      <div className="field-grid">
                        <SearchSelect label={`Proyecto Jira ${index + 1}`} value={binding.project_key} onChange={value => updateJiraBinding(index, "project_key", value)} onInputValue={value => updateJiraBinding(index, "project_key", value)} options={trackerProjects.jira.map(project => ({ value: project.id, label: project.name, description: project.id }))} placeholder="Buscar por nombre o clave…" required />
                        <TextField label={`Componente Jira ${index + 1} (opcional)`} value={binding.component} onChange={(value) => updateJiraBinding(index, "component", value)} placeholder="backend" hint="Vacío: el proyecto completo usa ese repositorio." />
                        <RepositoryPicker label={`Repositorio Jira ${index + 1}`} value={binding.repository} repositories={repositories} onChange={(value) => updateJiraBinding(index, "repository", value)} />
                      </div>
                      <button className="button ghost" onClick={() => update("jiraBindings", form.jiraBindings.filter((_, position) => position !== index))}>Eliminar asociación {index + 1}</button>
                    </details>)}
                  </div>
                  <button className="button secondary" onClick={() => update("jiraBindings", [...form.jiraBindings, { project_key: "", component: "", repository: "" }])}>Añadir asociación Jira</button>
                  <section className="jira-type-rules" aria-label="Rama base por tipo de incidencia">
                    <h3>Rama base por tipo de incidencia</h3>
                    <p className="help-text">Sin una regla, se usa la rama base del repositorio asociado. Las reglas se aplican a todos los proyectos Jira con ese tipo y conservan su workflow.</p>
                    {form.jiraTypeBranches.map((rule, index) => <div className="provider-panel" key={index}>
                      <div className="field-grid">
                        <TextField label={`Tipo Jira ${index + 1}`} value={rule.issue_type} onChange={value => update("jiraTypeBranches", form.jiraTypeBranches.map((row, position) => position === index ? {...row, issue_type: value} : row))} hint="Nombre exacto del tipo de incidencia." required />
                        <TextField label={`Rama base Jira ${index + 1}`} value={rule.base_branch} onChange={value => update("jiraTypeBranches", form.jiraTypeBranches.map((row, position) => position === index ? {...row, base_branch: value} : row))} required />
                      </div>
                      <button className="button ghost" onClick={() => update("jiraTypeBranches", form.jiraTypeBranches.filter((_, position) => position !== index))}>Eliminar regla Jira {index + 1}</button>
                    </div>)}
                    <button className="button secondary" onClick={() => update("jiraTypeBranches", [...form.jiraTypeBranches, {issue_type: "", base_branch: ""}])}>Añadir regla de rama Jira</button>
                  </section>
                </div>
              )}
              {form.linearEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon linear"><IntegrationLogo provider="linear" /></div>
                    <div>
                      <strong>Ámbito Linear</strong>
                      <span>Solo se ejecutan issues con la etiqueta elegida.</span>
                    </div>
                  </div>
                  <button className="button secondary" disabled={busy} onClick={() => loadProjects("linear")}>Cargar equipos y proyectos de Linear</button>
                  <div className="field-grid">
                    <RepositoryPicker
                      label="Repositorio para este equipo/proyecto"
                      value={form.linearRepositoryName}
                      repositories={repositories}
                      onChange={(value) => update("linearRepositoryName", value)}
                    />
                    <SearchSelect label="Equipo de Linear" value={form.linearTeamId} onChange={value => update("linearTeamId", value)} onInputValue={value => update("linearTeamId", value)} options={trackerProjects.teams.map(team => ({ value: team.id, label: team.name, description: team.id }))} placeholder="Buscar equipo o introducir ID…" required />
                    <SearchSelect label="Proyecto de Linear (opcional)" value={form.linearProjectId} onChange={value => update("linearProjectId", value)} onInputValue={value => update("linearProjectId", value)} options={trackerProjects.linear.map(project => ({ value: project.id, label: project.name, description: project.id }))} placeholder="Buscar proyecto o introducir ID…" hint="Vacío: todo el equipo. Los proyectos se consultan en tu espacio; el equipo elegido limita las issues." />
                    <TextField label="Etiqueta de activación" value={form.linearReadyLabel} onChange={(value) => update("linearReadyLabel", value)} placeholder="agent-ready" required />
                    <NumberField label="Frecuencia de consulta" value={form.linearInterval} min={5} onChange={(value) => update("linearInterval", value)} hint="Intervalo mínimo: 5 segundos." />
                  </div>
                </div>
              )}
              <details className="provider-panel repository-manager" open={!options.config_exists}>
                <summary>Gestionar catálogo de repositorios ({repositories.length})</summary>
                <div className="provider-heading">
                  <div className="provider-icon repo"><GitPullRequest size={17} /></div>
                  <div>
                    <strong>Catálogo de repositorios disponibles</strong>
                    <span>Añade o edita repositorios aquí. Las asociaciones Jira/Linear anteriores determinan cuál se usa para cada tarea.</span>
                  </div>
                  <button className="button secondary" onClick={() => editRepository()} disabled={busy}>
                    Añadir repositorio
                  </button>
                </div>
                <TextField
                  label="Carpeta de trabajo compartida"
                  value={form.workspaceRoot}
                  onChange={(value) => update("workspaceRoot", value)}
                  placeholder="C:/AgentWorkspaces"
                  required
                  hint="Cada repositorio mantiene su carpeta local y rama base."
                />
                <SearchField aria-label="Buscar en el catálogo de repositorios" placeholder="Buscar por nombre o URL…" value={repositorySearch} onChange={setRepositorySearch} />
                <p className="help-text">{repositories.length} repositorios disponibles</p>
                <div className="repository-manager-list" aria-label="Catálogo de repositorios">
                  {repositories.filter((repository) => `${repository.name} ${repository.display_name ?? ""} ${repository.url}`.toLocaleLowerCase().includes(repositorySearch.toLocaleLowerCase())).slice(0, 50).map((repository) => (
                    <div className="repository-manager-row" key={repository.name}>
                      <div className="repository-manager-copy">
                        <strong>{repository.display_name ?? repository.name}</strong>
                        <span>{repository.url}</span>
                        <small>Rama {repository.base_branch} · {repository.local_path}{repository.credentials_configured ? " · credenciales guardadas" : ""}</small>
                      </div>
                      <div className="repository-manager-actions">
                        <button className="button secondary" onClick={() => editRepository(repository)} disabled={busy}>Editar</button>
                        <button className="button ghost" onClick={() => deleteRepository(repository.name)} disabled={busy || repositories.length < 2}>Eliminar</button>
                      </div>
                    </div>
                  ))}
                  {repositories.length === 0 && <p className="repository-muted">Aún no hay repositorios configurados.</p>}
                </div>
                {repositories.length > 50 && <p className="help-text">Hasta 50 resultados visibles. Busca por nombre para localizar otros repositorios.</p>}
                {repositoryEditorOpen && (
                  <div className="repository-editor">
                    <div className="section-title">
                      <div><h3>{editingRepository ? `Editar ${editingRepository}` : "Nuevo repositorio"}</h3><p>El nombre interno se mantiene estable para conservar asociaciones y prompts.</p></div>
                      <button className="button ghost" onClick={() => editRepository()}>Cancelar</button>
                    </div>
                    <div className="field-grid">
                      <TextField label="Nombre interno" value={repositoryDraft.name} onChange={(value) => { setRepositoryVerified(false); setRepositoryDraft((current) => ({ ...current, name: value })); }} placeholder="backend" required disabled={Boolean(editingRepository)} />
                      <TextField label="URL Git del repositorio" value={repositoryDraft.url} onChange={(value) => { setRepositoryVerified(false); setRepositoryDraft((current) => ({ ...current, url: value })); }} placeholder="https://github.com/empresa/repo.git" required hint="Admite HTTPS y SSH; no incluyas el token en la URL." />
                      <TextField label="Rama base" value={repositoryDraft.base_branch} onChange={(value) => { setRepositoryVerified(false); setRepositoryDraft((current) => ({ ...current, base_branch: value })); }} placeholder="main" required />
                      <TextField label="Carpeta local del repositorio" value={repositoryDraft.local_path} onChange={(value) => { setRepositoryVerified(false); setRepositoryDraft((current) => ({ ...current, local_path: value })); }} placeholder="C:/AgentRepos/backend" required hint="Frog clonará o actualizará aquí el remoto." />
                      <TextField label="Usuario Git (opcional)" value={repositoryDraft.git_username} onChange={(value) => { setRepositoryVerified(false); setRepositoryDraft((current) => ({ ...current, git_username: value })); }} placeholder={repositories.find((item) => item.name === editingRepository)?.credentials_configured ? "Credencial guardada; opcional" : "Solo para un repositorio privado"} />
                      <TextField label="Token Git (opcional)" value={repositoryDraft.git_token} onChange={(value) => { setRepositoryVerified(false); setRepositoryDraft((current) => ({ ...current, git_token: value })); }} type="password" placeholder={options.credential_storage === "database" ? "Se guarda cifrado" : "Se guarda localmente en .env"} />
                    </div>
                    <div className="provider-actions">
                      <span className="help-text">{options.credential_storage === "database" ? "Las credenciales se guardan cifradas por repositorio." : "Las credenciales se guardan por repositorio en el archivo local .env."}</span>
                      <div className="repository-manager-actions">
                        <button className="button secondary" onClick={checkRepositoryDraft} disabled={busy || !repositoryDraft.url}>Probar remoto Git</button>
                        <button className="button primary" onClick={saveRepository} disabled={busy || !repositoryDraft.name || !repositoryDraft.local_path || !repositoryDraft.url || !repositoryDraft.base_branch || !repositoryVerified}>Guardar repositorio</button>
                      </div>
                    </div>
                  </div>
                )}
                {repositoryMessage && <p className="repository-manager-message" role="status">{repositoryMessage}</p>}
              </details>
              {form.bitbucketEnabled && (
                <div className="provider-panel compact-panel">
                  <div className="provider-heading">
                    <div className="provider-icon bitbucket"><IntegrationLogo provider="bitbucket" /></div>
                    <div>
                      <strong>Ámbito de revisiones</strong>
                      <span>
                        Se consultan las PR abiertas asignadas a la cuenta
                        conectada.
                      </span>
                    </div>
                  </div>
                  <NumberField
                    label="Frecuencia de consulta"
                    value={form.bitbucketInterval}
                    min={5}
                    onChange={(value) => update("bitbucketInterval", value)}
                    hint="Intervalo mínimo: 5 segundos."
                  />
                </div>
              )}
              {form.githubEnabled && (
                <div className="provider-panel compact-panel">
                  <div className="provider-heading">
                    <div className="provider-icon github"><IntegrationLogo provider="github" /></div>
                    <div>
                      <strong>Ámbito de revisiones GitHub</strong>
                      <span>Se procesan PRs abiertas con review solicitada a tu usuario.</span>
                    </div>
                  </div>
                  <NumberField label="Frecuencia de consulta" value={form.githubInterval} min={5} onChange={(value) => update("githubInterval", value)} hint="Intervalo mínimo: 5 segundos." />
                </div>
              )}
              <div className="summary-strip">
                <div>
                  <span className="summary-label">CLI</span>
                  <strong>
                    {form.backend === "codex_cli" ? "Codex CLI" : "Claude Code"}
                  </strong>
                </div>
                <div>
                  <span className="summary-label">Conexiones</span>
                  <strong>
                    {enabledCount ? `${enabledCount} seleccionadas` : "Ninguna"}
                  </strong>
                </div>
                <div>
                  <span className="summary-label">{options.credential_storage === "database" ? "Almacenamiento" : "Archivo"}</span>
                  <strong>
                    {options.credential_storage === "database" ? "Base de datos del control plane" : <code>{options.config_path}</code>}
                  </strong>
                </div>
              </div>
              {options.config_exists && (
                <Notice kind="info">
                  {options.credential_storage === "database" ? "Guarda los cambios y pulsa Aplicar cambios para activarlos." : "Esta instalación usa archivos de configuración. Guardar actualiza esos archivos; la activación sin reinicio requiere importar primero la configuración a la base de datos."}
                </Notice>
              )}
            </section>
          )}

          {options.credential_storage === "database" && <ManagedConfigurationPanel key={savedRevision} onCredentialChange={(name) => {
            if (["OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "ANTHROPIC_API_KEY"].includes(name)) update("cliAuthenticated", false);
            const provider = name.startsWith("JIRA_") ? "jira" : name.startsWith("LINEAR_") ? "linear" : name.startsWith("BITBUCKET_") ? "bitbucket" : name.startsWith("GITHUB_") ? "github" : null;
            if (provider) setChecks((current) => ({...current, [provider]: ""}));
          }} />}
          <div ref={feedback} tabIndex={-1} className="setup-feedback" aria-live="polite">
            {error && <div role="alert"><Notice kind="error">{error}</Notice></div>}
            {saved && <Notice kind="success">{saved}</Notice>}
            {applying && <Notice kind="info">{activationMessage}</Notice>}
            {(options.config_exists || saved) && (options.credential_storage === "database" ? <div className="provider-actions"><span className="help-text">Aplica lo guardado sin reiniciar la aplicación. Si hay tareas en curso, se esperará a que terminen.</span><button className="button secondary" disabled={busy} onClick={applyConfiguration}>{options.config_exists ? "Aplicar cambios" : "Empezar"}</button></div> : <Notice kind="info"><strong>Configuración en archivos</strong><p>Para aplicar cambios sin reiniciar, importa primero esta instalación a la base de datos cifrada. Conserva una copia de seguridad y sigue la <a href="/docs">documentación de la instalación</a> y la guía <code>docs/guides/product-configuration.md</code>. Hasta migrar, los cambios guardados requieren reiniciar el servicio.</p></Notice>)}
            {step === 3 && missing.length > 0 && <div className="notice info"><div>
              <strong>Falta completar antes de guardar:</strong>
              <ul>{missing.map((item) => <li key={item.message}><button className="button ghost" onClick={() => setStep(item.step)}>Paso {item.step + 1}: {item.message}</button></li>)}</ul>
            </div></div>}
          </div>
          <footer className="footer-nav">
            <button
              className="button ghost"
              onClick={() => setStep(Math.max(step - 1, 0))}
              disabled={step === 0}
            >
              <ArrowLeft size={16} />
              Anterior
            </button>
            <div className="footer-right">
              <span className="save-hint">
                <ShieldCheck size={14} />
                {options.credential_storage === "database" ? "Se guardará en la base de datos" : "Se guardará en este equipo"}
              </span>
              {step < 3 ? (
                <button
                  className="button primary"
                  onClick={() => {
                    setError("");
                    setSaved("");
                    setStep(step + 1);
                  }}
                >
                  <span>Continuar</span>
                  <ArrowRight size={16} />
                </button>
              ) : (
                <button
                  className="button primary"
                  onClick={save}
                  disabled={busy}
                >
                  {busy && <LoaderCircle className="spin" size={16} />}
                  <span>Guardar configuración</span>
                  <Check size={16} />
                </button>
              )}
            </div>
          </footer>
        </main>
      </div>
    </div>
  );
}

function IntegrationRow({
  icon,
  title,
  category,
  description,
  enabled = false,
  onChange,
  badge,
  disabled = false,
}: {
  icon: React.ReactNode;
  title: string;
  category: string;
  description: string;
  enabled?: boolean;
  onChange?: (value: boolean) => void;
  badge: string;
  disabled?: boolean;
}) {
  return (
    <div className={`integration-row ${disabled ? "is-disabled" : ""}`}>
      <div className="integration-icon">{icon}</div>
      <div className="integration-copy">
        <div className="integration-title">
          <strong>{title}</strong>
          <span>{category}</span>
        </div>
        <p>{description}</p>
      </div>
      <span className={`integration-badge ${disabled ? "muted" : ""}`}>
        {badge}
      </span>
      {disabled ? (
        <span className="not-toggle" aria-label="No disponible">
          —
        </span>
      ) : (
        <button
          role="switch"
          aria-checked={enabled}
          className={`toggle ${enabled ? "on" : ""}`}
          onClick={() => onChange?.(!enabled)}
          aria-label={`${enabled ? "Desactivar" : "Activar"} ${title}`}
        >
          <span />
        </button>
      )}
    </div>
  );
}
