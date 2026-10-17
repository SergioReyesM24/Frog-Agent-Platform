import { useEffect, useMemo, useState } from "react";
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

type Backend = "codex_cli" | "claude_code";
type Provider = "jira" | "bitbucket" | "linear" | "github";
type CodexProvider = "openai" | "azure";
type Options = {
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
  selected_cli: Backend;
  codex_cli: {
    provider: CodexProvider;
    base_url: string;
    model: string;
    azure_credentials_configured: boolean;
  };
  cli: Record<Backend, { installed: boolean }>;
  jira: {
    enabled: boolean;
    base_url: string;
    project_key: string;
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
  };
  linear: {
    enabled: boolean;
    endpoint: string;
    team_id: string;
    project_id: string;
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
  };
  capabilities: Record<string, string>;
};

const steps = [
  { title: "CLI", subtitle: "Agente", icon: Code2 },
  { title: "Tecnologías", subtitle: "Servicios", icon: Workflow },
  { title: "Conexión", subtitle: "Credenciales", icon: KeyRound },
  { title: "Alcance", subtitle: "Listo para arrancar", icon: Rocket },
];

const initialForm = {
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
  jiraProjectKey: "PROJECT",
  jiraJql: "project = PROJECT",
  jiraReadyLabel: "agent-ready",
  jiraInterval: 30,
  repositoryName: "my-repository",
  repositoryLocalPath: "./repositories/my-repository",
  repositoryUrl: "https://github.com/company/repository.git",
  gitUsername: "",
  gitToken: "",
  repositoryVerified: false,
  baseBranch: "main",
  workspaceRoot: "./workspaces",
  bitbucketBaseUrl: "https://bitbucket.example.com",
  bitbucketUsername: "",
  bitbucketToken: "",
  bitbucketInterval: 60,
  linearEndpoint: "https://api.linear.app/graphql",
  linearToken: "",
  linearTeamId: "",
  linearProjectId: "",
  linearReadyLabel: "agent-ready",
  linearInterval: 30,
  githubApiUrl: "https://api.github.com",
  githubToken: "",
  githubOwner: "",
  githubRepository: "",
  githubInterval: 60,
};

type Form = typeof initialForm;

async function request<T>(url: string, body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method: body ? "POST" : "GET",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const payload = await response.json();
  if (!response.ok)
    throw new Error(payload.detail || "No se pudo completar la operación.");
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
}: {
  label: string;
  value: string | number;
  onChange: (value: string) => void;
  type?: string;
  placeholder?: string;
  required?: boolean;
  hint?: string;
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

export function Setup() {
  const [options, setOptions] = useState<Options | null>(null);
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
  const enabledCount = [form.jiraEnabled, form.bitbucketEnabled, form.linearEnabled, form.githubEnabled].filter(Boolean).length;

  const update = <K extends keyof Form>(key: K, value: Form[K]) => {
    setForm((current) => ({ ...current, [key]: value }));
    if (["codexProvider", "codexBaseUrl", "codexModel", "azureOpenAiKey"].includes(String(key))) {
      setForm((current) => ({ ...current, cliAuthenticated: false }));
      setCliMessage("");
    }
    if (String(key).startsWith("jira"))
      setChecks((current) => ({ ...current, jira: "" }));
    if (String(key).startsWith("bitbucket"))
      setChecks((current) => ({ ...current, bitbucket: "" }));
    if (String(key).startsWith("linear"))
      setChecks((current) => ({ ...current, linear: "" }));
    if (String(key).startsWith("github"))
      setChecks((current) => ({ ...current, github: "" }));
    if (
      [
        "repositoryName",
        "repositoryLocalPath",
        "repositoryUrl",
        "gitUsername",
        "gitToken",
      ].includes(String(key))
    )
      setForm((current) => ({ ...current, repositoryVerified: false }));
  };

  useEffect(() => {
    request<Options>("/api/setup/options")
      .then((data) => {
        setOptions(data);
        setForm((current) => ({
          ...current,
          backend: data.selected_cli,
          codexProvider: data.codex_cli.provider,
          codexBaseUrl: data.codex_cli.base_url,
          codexModel: data.codex_cli.model,
          workspaceRoot: data.workspace_root,
          repositoryName: data.repository.name,
          repositoryLocalPath: data.repository.local_path,
          repositoryUrl: data.repository.url,
          baseBranch: data.repository.base_branch,
          jiraEnabled: data.jira.enabled,
          bitbucketEnabled: data.bitbucket.enabled,
          linearEnabled: data.linear.enabled,
          githubEnabled: data.github.enabled,
          jiraBaseUrl: data.jira.base_url,
          jiraProjectKey: data.jira.project_key,
          jiraJql: data.jira.jql,
          jiraReadyLabel: data.jira.ready_label,
          jiraInterval: data.jira.poll_interval_seconds,
          bitbucketBaseUrl: data.bitbucket.base_url,
          bitbucketInterval: data.bitbucket.poll_interval_seconds,
          linearEndpoint: data.linear.endpoint,
          linearTeamId: data.linear.team_id,
          linearProjectId: data.linear.project_id,
          linearReadyLabel: data.linear.ready_label,
          linearInterval: data.linear.poll_interval_seconds,
          githubApiUrl: data.github.api_url,
          githubOwner: data.github.owner,
          githubRepository: data.github.repository,
          githubInterval: data.github.poll_interval_seconds,
        }));
      })
      .catch((reason: Error) => setError(reason.message));
  }, []);

  const selectedCliAvailable = useMemo(
    () => options?.cli[form.backend].installed ?? false,
    [options, form.backend],
  );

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
    setBusy(true);
    setError("");
    setChecks((current) => ({ ...current, [provider]: "" }));
    const body = provider === "jira"
      ? { provider, base_url: form.jiraBaseUrl, token: form.jiraToken }
      : provider === "bitbucket"
        ? {
            provider,
            base_url: form.bitbucketBaseUrl,
            username: form.bitbucketUsername,
            token: form.bitbucketToken,
          }
        : provider === "linear"
          ? { provider, endpoint: form.linearEndpoint, token: form.linearToken }
          : {
              provider,
              api_url: form.githubApiUrl,
              owner: form.githubOwner,
              repository: form.githubRepository,
              token: form.githubToken,
            };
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

  async function checkRepository() {
    setBusy(true);
    setError("");
    update("repositoryVerified", false);
    try {
      const result = await request<{ message: string }>(
        "/api/setup/check-repository",
        {
          url: form.repositoryUrl,
          username: form.gitUsername,
          token: form.gitToken,
        },
      );
      update("repositoryVerified", true);
      setSaved(result.message);
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    setBusy(true);
    setError("");
    setSaved("");
    const body = {
      backend: form.backend,
      codex_provider: form.codexProvider,
      codex_base_url: form.codexBaseUrl,
      codex_model: form.codexModel,
      azure_openai_api_key: form.azureOpenAiKey,
      cli_authenticated: form.cliAuthenticated,
      jira_enabled: form.jiraEnabled,
      jira_verified: Boolean(checks.jira),
      jira_base_url: form.jiraBaseUrl,
      jira_token: form.jiraToken,
      jira_project_key: form.jiraProjectKey,
      jira_jql: form.jiraJql,
      jira_ready_label: form.jiraReadyLabel,
      jira_poll_interval_seconds: form.jiraInterval,
      repository_name: form.repositoryName,
      repository_local_path: form.repositoryLocalPath,
      repository_url: form.repositoryUrl,
      base_branch: form.baseBranch,
      workspace_root: form.workspaceRoot,
      bitbucket_enabled: form.bitbucketEnabled,
      bitbucket_verified: Boolean(checks.bitbucket),
      bitbucket_base_url: form.bitbucketBaseUrl,
      bitbucket_username: form.bitbucketUsername,
      bitbucket_token: form.bitbucketToken,
      bitbucket_poll_interval_seconds: form.bitbucketInterval,
      linear_enabled: form.linearEnabled,
      linear_verified: Boolean(checks.linear),
      linear_endpoint: form.linearEndpoint,
      linear_token: form.linearToken,
      linear_team_id: form.linearTeamId,
      linear_project_id: form.linearProjectId,
      linear_ready_label: form.linearReadyLabel,
      linear_poll_interval_seconds: form.linearInterval,
      github_enabled: form.githubEnabled,
      github_verified: Boolean(checks.github),
      github_api_url: form.githubApiUrl,
      github_token: form.githubToken,
      github_owner: form.githubOwner,
      github_repository: form.githubRepository,
      github_poll_interval_seconds: form.githubInterval,
      git_username: form.gitUsername,
      git_token: form.gitToken,
      repository_verified: form.repositoryVerified,
    };
    try {
      const result = await request<{ message: string; next_command: string }>(
        "/api/setup/save",
        body,
      );
      setSaved(`${result.message} Para arrancar: ${result.next_command}`);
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
          <h1>Prepara tu próximo salto<span className="heading-accent">.</span></h1>
          <p>Conecta tus herramientas y deja que tus agentes se pongan a trabajar.</p>
        </div>
        <span className="config-file">
          <span className="status-dot" />
          {options.config_exists ? "Configuración existente" : "Nueva instalación"}
        </span>
      </div>
      <div className="layout">
        <aside className="sidebar">
          <p className="eyebrow">TU CONFIGURACIÓN, EN 4 PASOS</p>
          <nav aria-label="Pasos de configuración">
            {steps.map((item, index) => {
              const Icon = item.icon;
              return (
                <button
                  className={`step-link ${step === index ? "active" : ""} ${step > index ? "complete" : ""}`}
                  key={item.title}
                  aria-current={step === index ? "step" : undefined}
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
              Los secretos se guardan localmente en <code>.env</code>, fuera del
              control de versiones.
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

          {error && <Notice kind="error">{error}</Notice>}
          {saved && <Notice kind="success">{saved}</Notice>}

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
                      {options.cli[id].installed ? "Instalado" : "No detectado"}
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
                          <small>{provider === "azure" ? "Deployment y API key de Azure" : "Sesión del Codex CLI"}</small>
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
                          hint="Se guarda en .env y solo se inyecta al proceso Codex del runner."
                        />
                      </div>
                    </div>
                  )}
                </>
              )}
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
                  icon={<Workflow size={18} />}
                  title="Jira"
                  category="Tablero"
                  description="Tareas listas mediante JQL y etiqueta de activación."
                  enabled={form.jiraEnabled}
                  onChange={(value) => update("jiraEnabled", value)}
                  badge="Polling disponible"
                />
                <IntegrationRow
                  icon={<GitPullRequest size={18} />}
                  title="Bitbucket Data Center"
                  category="Pull requests"
                  description="Revisión asignada al usuario autenticado en Bitbucket."
                  enabled={form.bitbucketEnabled}
                  onChange={(value) => update("bitbucketEnabled", value)}
                  badge="Polling disponible"
                />
                <IntegrationRow
                  icon={<Workflow size={18} />}
                  title="Linear"
                  category="Tablero"
                  description="Issues con la etiqueta de activación en el team configurado."
                  enabled={form.linearEnabled}
                  onChange={(value) => update("linearEnabled", value)}
                  badge="Polling disponible"
                />
                <IntegrationRow
                  icon={<GitPullRequest size={18} />}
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
                    <div className="provider-icon jira">J</div>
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
                    <div className="provider-icon bitbucket">B</div>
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
                      Se comprobará acceso autenticado al servidor.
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
                      Probar conexión
                    </button>
                  </div>
                  {checks.bitbucket && (
                    <Notice kind="success">{checks.bitbucket}</Notice>
                  )}
                </div>
              )}
              {form.linearEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon linear">L</div>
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
                    <div className="provider-icon github">G</div>
                    <div>
                      <strong>GitHub</strong>
                      <span>API, repositorio y token</span>
                    </div>
                  </div>
                  <div className="field-grid">
                    <TextField label="URL base de la API" value={form.githubApiUrl} onChange={(value) => update("githubApiUrl", value)} placeholder="https://api.github.com" required hint="Para GitHub Enterprise, usa la raíz REST /api/v3." />
                    <TextField label="Owner" value={form.githubOwner} onChange={(value) => update("githubOwner", value)} placeholder="organizacion" required />
                    <TextField label="Repositorio" value={form.githubRepository} onChange={(value) => update("githubRepository", value)} placeholder="proyecto" required />
                    <TextField label="Personal access token" value={form.githubToken} onChange={(value) => update("githubToken", value)} type="password" placeholder={options.github.credentials_configured ? "Credencial local disponible; opcional" : "Permisos de lectura y escritura de PRs"} required={!options.github.credentials_configured} />
                  </div>
                  <div className="provider-actions">
                    <span className="help-text">La prueba lee la cuenta y el repositorio configurado.</span>
                    <button className="button secondary" onClick={() => checkProvider("github")} disabled={busy || (!form.githubToken && !options.github.credentials_configured) || !form.githubOwner || !form.githubRepository}>
                      <ShieldCheck size={16} /> Probar conexión
                    </button>
                  </div>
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
                  <h2>Ámbito de trabajo</h2>
                  <p>
                    Configura el filtro del tablero, el repositorio y el ritmo
                    de consulta.
                  </p>
                </div>
                <span className="section-tag">Local</span>
              </div>
              {form.jiraEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon jira">J</div>
                    <div>
                      <strong>Ámbito Jira</strong>
                      <span>
                        Las issues deben llevar la etiqueta configurada.
                      </span>
                    </div>
                  </div>
                  <div className="field-grid">
                    <TextField
                      label="Clave del proyecto"
                      value={form.jiraProjectKey}
                      onChange={(value) => update("jiraProjectKey", value)}
                      placeholder="APP"
                      required
                      hint="Se usa para vincular el proyecto Jira con el repositorio."
                    />
                    <TextField
                      label="Etiqueta lista para agente"
                      value={form.jiraReadyLabel}
                      onChange={(value) => update("jiraReadyLabel", value)}
                      placeholder="agent-ready"
                      required
                    />
                    <TextField
                      label="Filtro JQL"
                      value={form.jiraJql}
                      onChange={(value) => update("jiraJql", value)}
                      placeholder="project = APP AND status = 'To Do'"
                      required
                    />
                    <NumberField
                      label="Frecuencia de consulta"
                      value={form.jiraInterval}
                      min={5}
                      onChange={(value) => update("jiraInterval", value)}
                    />
                  </div>
                </div>
              )}
              {form.linearEnabled && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon linear">L</div>
                    <div>
                      <strong>Ámbito Linear</strong>
                      <span>Solo se ejecutan issues con la etiqueta elegida.</span>
                    </div>
                  </div>
                  <div className="field-grid">
                    <TextField label="ID del team" value={form.linearTeamId} onChange={(value) => update("linearTeamId", value)} placeholder="UUID del team" required hint="Copia el UUID desde Linear (menú de comandos, Copiar UUID)." />
                    <TextField label="ID del proyecto (opcional)" value={form.linearProjectId} onChange={(value) => update("linearProjectId", value)} placeholder="UUID del proyecto" hint="Vacío = todo el team." />
                    <TextField label="Etiqueta de activación" value={form.linearReadyLabel} onChange={(value) => update("linearReadyLabel", value)} placeholder="agent-ready" required />
                    <NumberField label="Frecuencia de consulta" value={form.linearInterval} min={5} onChange={(value) => update("linearInterval", value)} hint="Intervalo mínimo: 5 segundos." />
                  </div>
                </div>
              )}
              {(form.jiraEnabled || form.linearEnabled || form.githubEnabled) && (
                <div className="provider-panel">
                  <div className="provider-heading">
                    <div className="provider-icon repo">
                      <GitPullRequest size={17} />
                    </div>
                    <div>
                      <strong>Repositorio de tareas</strong>
                      <span>
                        La URL Git es independiente del host de la API del
                        tablero.
                      </span>
                    </div>
                  </div>
                  <div className="field-grid">
                    <TextField
                      label="Nombre interno"
                      value={form.repositoryName}
                      onChange={(value) => update("repositoryName", value)}
                      placeholder="backend"
                      required
                    />
                    <TextField
                      label="URL Git del repositorio"
                      value={form.repositoryUrl}
                      onChange={(value) => update("repositoryUrl", value)}
                      placeholder="https://github.com/empresa/repo.git"
                      required
                      hint="Admite GitHub, GitHub Enterprise, Bitbucket, GitLab y URLs SSH."
                    />
                    <TextField
                      label="Rama base"
                      value={form.baseBranch}
                      onChange={(value) => update("baseBranch", value)}
                      placeholder="main"
                      required
                    />
                    <TextField
                      label="Carpeta de trabajo"
                      value={form.workspaceRoot}
                      onChange={(value) => update("workspaceRoot", value)}
                      placeholder="C:/AgentWorkspaces"
                      required
                    />
                    <TextField
                      label="Carpeta local del repositorio"
                      value={form.repositoryLocalPath}
                      onChange={(value) => update("repositoryLocalPath", value)}
                      placeholder="C:/AgentRepos/service"
                      required
                      hint="Frog clonará o actualizará aquí el remoto configurado."
                    />
                    <TextField
                      label="Usuario Git (opcional)"
                      value={form.gitUsername}
                      onChange={(value) => update("gitUsername", value)}
                      placeholder={
                        options.repository.credentials_configured
                          ? "Credencial local disponible; opcional"
                          : "Solo si el repositorio es privado"
                      }
                      hint={
                        options.repository.credentials_configured
                          ? "Se reutilizan las credenciales locales si dejas estos campos vacíos."
                          : undefined
                      }
                    />
                    <TextField
                      label="Token Git (opcional)"
                      value={form.gitToken}
                      onChange={(value) => update("gitToken", value)}
                      type="password"
                      placeholder="Permiso de lectura y escritura"
                    />
                  </div>
                  <div className="provider-actions">
                    <span className="help-text">
                      Se comprueba acceso de lectura; el token se mantiene
                      local.
                    </span>
                    <button
                      className="button secondary"
                      onClick={checkRepository}
                      disabled={busy || !form.repositoryUrl}
                    >
                      <ShieldCheck size={16} />
                      Probar remoto Git
                    </button>
                  </div>
                  {form.repositoryVerified && (
                    <Notice kind="success">Remoto Git accesible.</Notice>
                  )}
                </div>
              )}
              {form.bitbucketEnabled && (
                <div className="provider-panel compact-panel">
                  <div className="provider-heading">
                    <div className="provider-icon bitbucket">B</div>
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
                    <div className="provider-icon github">G</div>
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
                  <span className="summary-label">Archivo</span>
                  <strong>
                    <code>{options.config_path}</code>
                  </strong>
                </div>
              </div>
              {options.config_exists && (
                <Notice kind="info">
                  Se actualizarán las secciones de CLI y tecnologías
                  seleccionadas del archivo actual. La configuración local puede
                  contener comentarios que se normalizarán al guardar.
                </Notice>
              )}
            </section>
          )}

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
                Guardado solo en este equipo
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
                  disabled={
                    busy ||
                    !form.cliAuthenticated ||
                    !enabledCount ||
                    (form.jiraEnabled && !checks.jira) ||
                    (form.bitbucketEnabled && !checks.bitbucket) ||
                    (form.linearEnabled && !checks.linear) ||
                    (form.githubEnabled && !checks.github) ||
                    ((form.jiraEnabled || form.linearEnabled || form.githubEnabled) && !form.repositoryVerified)
                  }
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
