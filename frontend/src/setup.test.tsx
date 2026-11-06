// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Setup } from "./setup";

const repos = ["frontend", "backend"].map((name) => ({name, local_path: `/repos/${name}`, url: `https://git.example/${name}.git`, base_branch: "main", credentials_configured: true}));
const options = {
  config_exists: false, config_path: "config.json", credential_storage: "files", runtime_backend: "local",
  workspace_root: "/workspaces", repository: repos[0], repositories: repos, selected_cli: "codex_cli",
  codex_cli: {provider: "openai", base_url: "", model: "", azure_credentials_configured: false},
  claude_code: {base_url: "https://api.anthropic.com"}, cli: {codex_cli: {installed: true}, claude_code: {installed: true}},
  jira: {enabled: true, base_url: "https://jira.example", project_key: "APP", repository: "frontend", jql: "project in (APP, WEB)", ready_label: "agent-ready", poll_interval_seconds: 30, credentials_configured: true, base_branch_rules: [] as {issue_type: string; base_branch: string}[]},
  bitbucket: {enabled: false, base_url: "https://git.example", poll_interval_seconds: 60, credentials_configured: false, repositories: [], available_repositories: []},
  github: {enabled: false, api_url: "https://api.github.com", owner: "", repository: "", poll_interval_seconds: 60, credentials_configured: false, repositories: [], available_repositories: []},
  linear: {enabled: false, endpoint: "https://api.linear.app/graphql", team_id: "", project_id: "", repository: "", ready_label: "agent-ready", poll_interval_seconds: 30, credentials_configured: false}, capabilities: {},
};
let setupOptions = options;
let rejectSave = false;
let posted: Record<string, unknown> | undefined;
const scroll = vi.fn();
beforeEach(() => {
  setupOptions = options; rejectSave = false; posted = undefined; scroll.mockClear();
  Element.prototype.scrollIntoView = scroll;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/setup/options") return {ok: true, json: async () => setupOptions};
    if (url === "/api/setup/save") {
      posted = JSON.parse(String(init?.body));
      return {ok: !rejectSave, json: async () => rejectSave ? {detail: "La asociación Jira no es válida."} : {message: "Configuración guardada", restart_required: true}};
    }
    return {ok: true, json: async () => ({installed: true, authenticated: true, message: "Conexión verificada"})};
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

async function prepare() {
  render(<Setup />);
  await screen.findByText("Elige tu CLI");
  fireEvent.click(screen.getByRole("button", {name: "Probar CLI"}));
  await screen.findByText("Conexión verificada");
  fireEvent.click(screen.getByRole("button", {name: "Paso 3: Conexión"}));
  fireEvent.click(screen.getByRole("button", {name: "Probar conexión"}));
  await screen.findByText("Conexión verificada");
  fireEvent.click(screen.getByRole("button", {name: "Paso 4: Alcance"}));
}

describe("Setup configuration feedback", () => {
  it.each(["github", "bitbucket"] as const)("discovers %s repositories unselected and supports bulk selection of all filtered results", async provider => {
    const discovered = Array.from({length: 100}, (_, index) => ({
      id: String(index), name: `${index < 70 ? "service" : "sandbox"}-${index}`,
      full_name: `team/${index < 70 ? "service" : "sandbox"}-${index}`,
      owner: "team", project_key: "TEAM", slug: `${index < 70 ? "service" : "sandbox"}-${index}`,
      clone_url: `https://git.example/${index}.git`, default_branch: "main", private: "true",
    }));
    setupOptions = {...options, config_exists: true, [provider]: {...options[provider], enabled: true, credentials_configured: true, username_configured: true}} as typeof options;
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, init) => {
      if (String(input) === "/api/setup/discover-repositories") return {ok: true, json: async () => ({message: "Catálogo actualizado", repositories: discovered})} as Response;
      return original(input, init);
    });
    render(<Setup />); await screen.findByText("Proyectos y repositorios");
    fireEvent.click(screen.getByRole("button", {name: "Paso 3: Conexión"}));
    fireEvent.click(screen.getByRole("button", {name: "Leer repositorios"}));
    await screen.findByText("0 seleccionados de 100 · 100 resultados");
    expect(screen.getAllByRole("checkbox")).toHaveLength(50);
    expect(screen.getAllByRole("checkbox").every(input => !(input as HTMLInputElement).checked)).toBe(true);
    const search = screen.getByLabelText("Buscar repositorios accesibles");
    fireEvent.change(search, {target: {value: "sandbox-99"}});
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.change(search, {target: {value: "service"}});
    fireEvent.click(screen.getByRole("button", {name: "Seleccionar resultados (70)"}));
    expect(screen.getByText("71 seleccionados de 100 · 70 resultados")).toBeTruthy();
    expect(screen.getAllByRole("checkbox").every(input => (input as HTMLInputElement).checked)).toBe(true);
    fireEvent.click(screen.getByRole("button", {name: "Quitar selección de resultados"}));
    expect(screen.getByText("1 seleccionados de 100 · 70 resultados")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", {name: "Leer repositorios"}));
    await screen.findByText("1 seleccionados de 100 · 70 resultados");
    fireEvent.change(search, {target: {value: "sandbox-99"}});
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(true);
    fireEvent.change(search, {target: {value: "service"}});
    fireEvent.click(screen.getByRole("button", {name: "Quitar toda la selección"}));
    expect(screen.getByText("0 seleccionados de 100 · 70 resultados")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", {name: "Leer repositorios"}));
    await screen.findByText("0 seleccionados de 100 · 70 resultados");
    fireEvent.change(search, {target: {value: "sandbox-99"}});
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
  });
  it("searches discovered Jira projects by name and saves their key", async () => {
    setupOptions = {...options, config_exists: true};
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, init) => {
      if (String(input) === "/api/setup/discover-projects") return {ok: true, json: async () => ({projects: [{id: "WEB", name: "Portal de clientes"}]})} as Response;
      return original(input, init);
    });
    render(<Setup />); await screen.findByText("Proyectos y repositorios");
    fireEvent.click(screen.getByRole("button", {name: "Cargar proyectos de Jira"}));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url) === "/api/setup/discover-projects")).toBe(true));
    const picker = screen.getByRole("combobox", {name: "Proyecto Jira 1"});
    fireEvent.focus(picker);
    fireEvent.change(picker, {target: {value: "portal"}});
    fireEvent.click(await screen.findByRole("option", {name: /Portal de clientes/}));
    fireEvent.click(screen.getByRole("button", {name: "Guardar configuración"}));
    await screen.findByText(/Configuración guardada/);
    expect(posted?.jira_bindings).toEqual([{project_key: "WEB", component: "", repository: "frontend"}]);
  });
  it("loads, edits, adds and removes Jira type branch rules through the form", async () => {
    setupOptions = {...options, config_exists: true, jira: {...options.jira, base_branch_rules: [{issue_type: "Bug", base_branch: "develop"}]} };
    render(<Setup />); await screen.findByText("Proyectos y repositorios");
    expect((screen.getByLabelText(/Rama base Jira 1/) as HTMLInputElement).value).toBe("develop");
    fireEvent.change(screen.getByLabelText(/Rama base Jira 1/), {target: {value: "release"}});
    fireEvent.click(screen.getByRole("button", {name: "Añadir regla de rama Jira"}));
    fireEvent.change(screen.getByLabelText(/Tipo Jira 2/), {target: {value: "Incidencia"}});
    fireEvent.change(screen.getByLabelText(/Rama base Jira 2/), {target: {value: "develop"}});
    fireEvent.click(screen.getByRole("button", {name: "Eliminar regla Jira 1"}));
    fireEvent.click(screen.getByRole("button", {name: "Guardar configuración"}));
    await screen.findByText(/Configuración guardada/);
    expect(posted?.jira_base_branch_rules).toEqual([{issue_type: "Incidencia", base_branch: "develop"}]);
  });
  it("resumes observing an existing activation when the settings page is reopened", async () => {
    setupOptions = {...options, config_exists: true, credential_storage: "database"};
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, init) => {
      if (String(input) === "/api/setup/activation")
        return {ok: true, json: async () => ({instance: "old", state: "waiting", message: "Esperando tareas actuales"})} as Response;
      return original(input, init);
    });
    render(<Setup />);
    await screen.findByText("Esperando tareas actuales");
    expect((screen.getByRole("button", {name: "Aplicar cambios"}) as HTMLButtonElement).disabled).toBe(true);
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url) === "/api/setup/apply")).toBe(false);
  });
  it("keeps observing a draining activation beyond sixty seconds", async () => {
    setupOptions = {...options, config_exists: true, credential_storage: "database"};
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, init) => {
      if (["/api/setup/apply", "/api/setup/activation"].includes(String(input)))
        return {ok: true, json: async () => ({instance: "old", state: "waiting", message: "Esperando tareas actuales"})} as Response;
      return original(input, init);
    });
    render(<Setup />); await screen.findByText("Proyectos y repositorios");
    vi.useFakeTimers();
    await act(async () => { fireEvent.click(screen.getByRole("button", {name: "Aplicar cambios"})); });
    await act(async () => { await vi.advanceTimersByTimeAsync(65000); });
    expect(screen.getByText("Esperando tareas actuales")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect((screen.getByRole("button", {name: "Aplicar cambios"}) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows activation failure and enables retry without discarding the saved form", async () => {
    setupOptions = {...options, config_exists: true, credential_storage: "database"};
    const original = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, init) => {
      if (String(input) === "/api/setup/apply") return {ok: true, json: async () => ({instance: "old", message: "Aplicando"})} as Response;
      if (String(input) === "/api/setup/activation") return {ok: true, json: async () => ({instance: "old", state: "failed", message: "No se pudo activar; borrador conservado"})} as Response;
      return original(input, init);
    });
    render(<Setup />); await screen.findByText("Proyectos y repositorios");
    fireEvent.click(screen.getByRole("button", {name: "Aplicar cambios"}));
    const error = await screen.findByRole("alert", {}, {timeout: 3000});
    expect(error.textContent).toContain("borrador conservado");
    expect((screen.getByRole("button", {name: "Aplicar cambios"}) as HTMLButtonElement).disabled).toBe(false);
    expect((screen.getByRole("combobox", {name: "Proyecto Jira 1"}) as HTMLInputElement).value).toBe("APP");
  });
  it("opens existing project settings and saves without rechecking unchanged connections", async () => {
    setupOptions = {...options, config_exists: true};
    render(<Setup />);
    await screen.findByText("Proyectos y repositorios");
    fireEvent.change(screen.getByRole("combobox", {name: "Proyecto Jira 1"}), {target: {value: "WEB"}});
    fireEvent.click(screen.getByRole("button", {name: "Guardar configuración"}));
    await screen.findByText(/Configuración guardada/);
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes("check-"))).toBe(false);
    expect(posted?.jira_bindings).toEqual([{project_key: "WEB", component: "", repository: "frontend"}]);
  });

  it("invalidates only the edited connection when reopening configured settings", async () => {
    setupOptions = {...options, config_exists: true};
    render(<Setup />); await screen.findByText("Proyectos y repositorios");
    fireEvent.click(screen.getByRole("button", {name: "Paso 3: Conexión"}));
    fireEvent.change(screen.getByLabelText(/URL del sitio Jira/), {target: {value: "https://other.example"}});
    fireEvent.click(screen.getByRole("button", {name: "Paso 4: Alcance"}));
    expect(screen.getByRole("button", {name: /Paso 3: Probar la conexión Jira/})).toBeTruthy();
    expect(screen.queryByRole("button", {name: /Paso 1: Verificar el CLI/})).toBeNull();
  });

  it("generates Jira scope from bindings without asking for JQL", async () => {
    setupOptions = {...options, config_exists: true, jira: {...options.jira, jql_mode: "projects"} as typeof options.jira};
    render(<Setup />); await screen.findByText("Proyectos y repositorios");
    expect(screen.queryByLabelText("Filtro JQL")).toBeNull();
    fireEvent.change(screen.getByRole("combobox", {name: "Proyecto Jira 1"}), {target: {value: "WEB"}});
    fireEvent.click(screen.getByRole("button", {name: "Guardar configuración"}));
    await screen.findByText(/Configuración guardada/);
    expect(posted?.jira_jql_mode).toBe("projects");
  });

  it("bounds rendered catalog rows while allowing search of the full catalog", async () => {
    const many = Array.from({length: 500}, (_, index) => ({...repos[0], name: `service-${index}`, url: `https://git.example/service-${index}.git`}));
    setupOptions = {...options, config_exists: true, repositories: many};
    render(<Setup />); await screen.findByText("Proyectos y repositorios");
    const catalog = screen.getByLabelText("Catálogo de repositorios");
    expect(catalog.querySelectorAll(".repository-manager-row")).toHaveLength(50);
    fireEvent.change(screen.getByLabelText("Buscar en el catálogo de repositorios"), {target: {value: "service-499"}});
    expect(within(catalog).getByText("service-499")).toBeTruthy();
    expect(catalog.querySelectorAll(".repository-manager-row")).toHaveLength(1);
  });

  it("saves several Jira associations after changing scope without rechecking credentials", async () => {
    await prepare();
    fireEvent.change(screen.getByRole("combobox", {name: "Proyecto Jira 1"}), {target: {value: "WEB"}});
    fireEvent.click(screen.getByRole("button", {name: "Añadir asociación Jira"}));
    fireEvent.change(screen.getByRole("combobox", {name: "Proyecto Jira 2"}), {target: {value: "APP"}});
    fireEvent.change(screen.getByLabelText(/^Repositorio Jira 2/), {target: {value: "backend"}});
    fireEvent.click(screen.getByRole("option", {name: /backend/}));
    fireEvent.click(screen.getByRole("button", {name: "Guardar configuración"}));
    await screen.findByText(/Configuración guardada/);
    expect(posted?.jira_bindings).toEqual([
      {project_key: "WEB", component: "", repository: "frontend"},
      {project_key: "APP", component: "", repository: "backend"},
    ]);
    const calls = vi.mocked(fetch).mock.calls.filter(([url]) => String(url) === "/api/setup/check-integration");
    expect(calls).toHaveLength(1);
  });

  it("shows a server 400 beside Save and focuses its feedback", async () => {
    await prepare(); rejectSave = true;
    fireEvent.click(screen.getByRole("button", {name: "Guardar configuración"}));
    const error = await screen.findByRole("alert");
    expect(error.textContent).toContain("La asociación Jira no es válida.");
    await waitFor(() => expect(document.activeElement?.className).toBe("setup-feedback"));
    expect(scroll).toHaveBeenCalled();
  });

  it("explains missing steps and filters the catalog without losing a binding", async () => {
    render(<Setup />); await screen.findByText("Elige tu CLI");
    fireEvent.click(screen.getByRole("button", {name: "Paso 4: Alcance"}));
    expect(screen.getByText("Falta completar antes de guardar:")).toBeTruthy();
    expect(screen.getByRole("button", {name: /Paso 1: Verificar el CLI/})).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Buscar en el catálogo de repositorios"), {target: {value: "backend"}});
    const catalog = screen.getByLabelText("Catálogo de repositorios");
    expect(within(catalog).queryByText("frontend")).toBeNull();
    expect(within(catalog).getByText("backend")).toBeTruthy();
    const repositoryPicker = screen.getByRole("combobox", {name: "Repositorio Jira 1"});
    fireEvent.focus(repositoryPicker);
    fireEvent.change(repositoryPicker, {target: {value: "backend"}});
    expect(screen.getByRole("option", {name: /backend/})).toBeTruthy();
    fireEvent.keyDown(repositoryPicker, {key: "Escape"});
    expect((repositoryPicker as HTMLInputElement).value).toBe("frontend");
  });

  it("offers a custom Claude endpoint and sends it to its connection probe", async () => {
    render(<Setup />); await screen.findByText("Elige tu CLI");
    fireEvent.click(screen.getByRole("button", {name: /Claude Code\s*Anthropic/}));
    fireEvent.change(screen.getByLabelText(/Endpoint de Claude Code/), {target: {value: "https://models.example/claude"}});
    fireEvent.change(screen.getByLabelText(/^Modelo de Claude Code/), {target: {value: "my-model"}});
    fireEvent.click(screen.getByRole("button", {name: "Probar CLI"}));
    await screen.findByText("Conexión verificada");
    const call = vi.mocked(fetch).mock.calls.find(([url]) => String(url) === "/api/setup/check-cli");
    expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({claude_base_url: "https://models.example/claude", claude_model: "my-model"});
  });
});

it("explains legacy migration before offering live activation", async () => {
  setupOptions = {...options, config_exists: true, credential_storage: "files"};
  render(<Setup />); await screen.findByText("Proyectos y repositorios");
  expect(screen.queryByRole("button", {name: "Aplicar cambios"})).toBeNull();
  expect(screen.queryByRole("button", {name: "Empezar"})).toBeNull();
  expect(screen.getByText("Configuración en archivos")).toBeTruthy();
  expect(screen.getByText(/Hasta migrar, los cambios guardados requieren reiniciar/)).toBeTruthy();
  expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url) === "/api/setup/apply")).toBe(false);
});
