// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { RepositoriesPage } from "./RepositoriesPage";

const dialogMethods = ["showModal", "close"] as const;
const originalDialogMethods = dialogMethods.map(name => Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, name));
afterEach(() => {
  cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); window.history.replaceState(null, "", "/");
  dialogMethods.forEach((name, index) => {
    const descriptor = originalDialogMethods[index];
    if (descriptor) Object.defineProperty(HTMLDialogElement.prototype, name, descriptor);
    else Reflect.deleteProperty(HTMLDialogElement.prototype, name);
  });
});
it("searches configured repositories and loads the selected repository's actions and history", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: string) => ({ok: true, json: async () => input.includes("/branches") ? [{name: "main", sha: "a".repeat(40)}] : input.includes("/runs") ? [] : {
    available: true, templates: [], agents: [], repositories: [
      {name: "api", display_name: "Platform API", base_branch: "main", can_create_pr: true, actions: [{id: "code-review", title: "Revisar API"}]},
      {name: "web", display_name: "Customer portal", base_branch: "develop", can_create_pr: true, actions: [{id: "code-review", title: "Revisar portal"}]},
    ],
  }})));
  render(<RepositoriesPage />);
  const picker = await screen.findByRole("combobox", {name: "Repositorio"});
  await screen.findByText("Revisar API");
  fireEvent.focus(picker);
  fireEvent.change(picker, {target: {value: "portal"}});
  expect(within(screen.getByRole("listbox")).getAllByRole("option")).toHaveLength(1);
  fireEvent.click(screen.getByRole("option", {name: /Customer portal/}));
  await screen.findByText("Revisar portal");
  expect(window.location.search).toBe("?repository=web");
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes("/runs?repository=web"))).toBe(true));
});

it("keeps one configuration panel when evaluation and action history refresh together", async()=>{
  vi.stubGlobal("fetch",vi.fn(async(input:string)=>({ok:true,json:async()=>
    input.includes("/change-evaluations/options") ? {environments:[]} :
    input.includes("/change-evaluations") || input.includes("/runs") ? [] :
    input.includes("/branches") ? [{name:"main",sha:"a".repeat(40)}] :
    {available:true,templates:[],agents:[],repositories:[{name:"app",base_branch:"main",actions:[]}]}})));
  render(<RepositoriesPage/>);
  fireEvent.click(await screen.findByRole("button",{name:"Evaluar cambio"}));
  await screen.findByText(/todavía no tiene entornos/);
  for(let i=0;i<3;i++){
    fireEvent.click(within(screen.getByRole("region",{name:"Historial de acciones"})).getByRole("button",{name:"Actualizar"}));
    await waitFor(()=>expect(screen.getAllByRole("region",{name:"Configuración de evaluación del repositorio"})).toHaveLength(1));
  }
  fireEvent.click(screen.getByRole("button",{name:"Cerrar evaluación"}));
  expect(screen.getAllByRole("button",{name:"Configurar evaluación"})).toHaveLength(1);
});

it.each(["button", "backdrop", "escape"])("closes a linked report with %s without reopening it", async method => {
  window.history.replaceState(null, "", "/repositories?repository=api&job=dead-code-job&keep=filter");
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = vi.fn(() => "blob:report");
    static revokeObjectURL = vi.fn();
  });
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {configurable: true, value: function (this: HTMLDialogElement) { this.setAttribute("open", ""); }});
  Object.defineProperty(HTMLDialogElement.prototype, "close", {configurable: true, value: function (this: HTMLDialogElement) { this.removeAttribute("open"); this.dispatchEvent(new Event("close")); }});
  vi.stubGlobal("fetch", vi.fn(async (input: string) => ({ok: true, json: async () => input.endsWith("/runs/dead-code-job")
    ? {id: "dead-code-job", repository: "api", title: "Código muerto", status: "SUCCESS", action: "dead-code", report: "# Informe", base_branch: "main", runtime_execution_id: "remote-execution"}
    : input.includes("/branches") ? [{name: "main", sha: "a".repeat(40)}] : input.includes("/runs") ? [] : {available: true, templates: [], agents: [], repositories: [{name: "api", base_branch: "main", actions: []}]},
  })));
  render(<RepositoriesPage />);
  const dialog = await screen.findByRole("dialog");
  expect(screen.getByRole("link", {name: "Ver ejecución y logs"}).getAttribute("href")).toContain("execution_id=remote-execution");
  vi.spyOn(dialog, "getBoundingClientRect").mockReturnValue({ left: 100, right: 700, top: 100, bottom: 600 } as DOMRect);
  // Clicking the report's own padding must not dismiss it.
  fireEvent.click(dialog, {clientX: 150, clientY: 150});
  expect((dialog as HTMLDialogElement).open).toBe(true);
  if (method === "button") fireEvent.click(screen.getByRole("button", {name: "Cerrar"}));
  else if (method === "backdrop") fireEvent.click(dialog, {clientX: 20, clientY: 20});
  else fireEvent(dialog, new Event("cancel", {cancelable: true}));
  await waitFor(() => expect((dialog as HTMLDialogElement).open).toBe(false));
  expect(new URL(window.location.href).searchParams.has("job")).toBe(false);
  expect(window.location.search).toBe("?repository=api&keep=filter");
  expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url).endsWith("/runs/dead-code-job"))).toHaveLength(1);
});


it("discovers branches, launches on the selection and manages custom analysis types", async () => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {configurable: true, value: function(this: HTMLDialogElement) {this.setAttribute("open", "");}});
  let custom: any = null;
  const changes: {url: string; method: string; body: any}[] = [];
  const fetchMock = vi.fn(async (input: string, options?: RequestInit) => {
    const method = options?.method || "GET";
    const body = options?.body ? JSON.parse(String(options.body)) : undefined;
    if (method !== "GET") changes.push({url: input, method, body});
    if (input.endsWith("/types") && method === "POST") custom = {...body, id: "custom-" + "a".repeat(32), custom: true};
    if (input.includes("/types/") && method === "PUT") custom = {...custom, ...body};
    if (method === "DELETE") {custom = null; return {ok: true, status: 204};}
    return {ok: true, json: async () => input.includes("/branches") ? [{name: "main", sha: "a".repeat(40)}, {name: "feature/audit", sha: "b".repeat(40)}]
      : input.includes("/runs") ? [] : {available: true, agents: ["reviewer"], templates: custom ? [custom] : [], repositories: [{name: "api", base_branch: "main", actions: [{id: "dead-code", title: "Código muerto"}, ...(custom ? [custom] : [])]}]}};
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<RepositoriesPage />);
  const branch = await screen.findByRole("combobox", {name: "Rama para el análisis"});
  await waitFor(() => expect((branch as HTMLInputElement).value).toBe("main"));
  fireEvent.click(branch);
  fireEvent.click(screen.getByRole("option", {name: /feature\/audit/}));
  fireEvent.click(screen.getByRole("button", {name: /Ejecutar análisis/}));
  await waitFor(() => expect(changes.some(change => change.body?.branch === "feature/audit")).toBe(true));
  fireEvent.click(screen.getByRole("button", {name: "Nuevo tipo de análisis"}));
  fireEvent.change(screen.getByRole("textbox", {name: "Nombre del análisis"}), {target: {value: "Seguridad propia"}});
  fireEvent.change(screen.getByRole("textbox", {name: "Instrucciones del análisis"}), {target: {value: "Inspecciona los controles de acceso"}});
  fireEvent.click(screen.getByRole("button", {name: "Guardar tipo de análisis"}));
  await screen.findByRole("heading", {name: "Seguridad propia"});
  fireEvent.click(within(screen.getByRole("heading", {name: custom.title}).closest("article")!).getByRole("button", {name: "Editar"}));
  fireEvent.change(screen.getByRole("textbox", {name: "Nombre del análisis"}), {target: {value: "Seguridad revisada"}});
  fireEvent.click(screen.getByRole("button", {name: "Guardar tipo de análisis"}));
  await screen.findByRole("heading", {name: "Seguridad revisada"});
  expect(changes.find(change => change.method === "PUT")?.body).toEqual({title: "Seguridad revisada", prompt: "Inspecciona los controles de acceso", agent: "reviewer", timeout_minutes: 30});
  fireEvent.click(within(screen.getByRole("heading", {name: custom.title}).closest("article")!).getByRole("button", {name: "Editar"}));
  fireEvent.click(screen.getByRole("button", {name: "Eliminar tipo"}));
  expect(screen.getByText(/Los informes y las ejecuciones existentes se conservarán/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", {name: "Confirmar eliminación"}));
  await waitFor(() => expect(screen.queryByRole("heading", {name: "Seguridad revisada"})).toBeNull());
  expect(changes.some(change => change.method === "DELETE")).toBe(true);
});


it("lets users edit every built-in analysis and exposes direct deletion only for custom types", async () => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {configurable: true, value: function(this: HTMLDialogElement) {this.setAttribute("open", "");}});
  const included = ["code-review", "bug-search", "dead-code", "stale-experiments", "flaky-tests", "ci-optimization"].map(id => ({id, title: id, prompt: `Original ${id}`, agent: "reviewer", timeout_minutes: 30, custom: false}));
  const custom = {id: "custom-" + "b".repeat(32), title: "Evaluar", prompt: "Evaluación propia", agent: "reviewer", timeout_minutes: 10, custom: true};
  const fetchMock = vi.fn(async (input: string, options?: RequestInit) => ({ok: true, json: async () => input.includes("/branches") ? [{name: "main", sha: "a".repeat(40)}]
    : input.includes("/runs") ? [] : {available: true, agents: ["reviewer"], templates: [...included, custom], repositories: [{name: "api", base_branch: "main", actions: [...included, custom]}]}}));
  vi.stubGlobal("fetch", fetchMock);
  render(<RepositoriesPage />);
  await screen.findByRole("heading", {name: "Evaluar"});
  expect(screen.getAllByRole("button", {name: "Editar"})).toHaveLength(7);
  expect(screen.getAllByRole("button", {name: /^Eliminar tipo /})).toHaveLength(1);
  fireEvent.click(within(screen.getByRole("heading", {name: "dead-code"}).closest("article")!).getByRole("button", {name: "Editar"}));
  const editor = screen.getByRole("dialog", {name: "Editar tipo de análisis"});
  expect(within(editor).queryByRole("button", {name: "Eliminar tipo"})).toBeNull();
  expect((within(editor).getByRole("textbox", {name: "Nombre del análisis"}) as HTMLInputElement).readOnly).toBe(true);
  fireEvent.change(within(editor).getByRole("textbox", {name: "Instrucciones del análisis"}), {target: {value: "Instrucciones actualizadas"}});
  fireEvent.click(within(editor).getByRole("button", {name: "Guardar tipo de análisis"}));
  await waitFor(() => expect(fetchMock.mock.calls.some(([url, options]) => url.endsWith("/templates") && options?.method === "PUT")).toBe(true));
  const update = fetchMock.mock.calls.find(([url, options]) => url.endsWith("/templates") && options?.method === "PUT")!;
  expect(JSON.parse(String(update[1]?.body))).toEqual({action: "dead-code", repository: null, template: {prompt: "Instrucciones actualizadas", agent: "reviewer", timeout_minutes: 30}});
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  fireEvent.click(screen.getByRole("button", {name: "Eliminar tipo Evaluar"}));
  expect(screen.getByRole("dialog", {name: "Eliminar tipo de análisis"})).toBeTruthy();
  expect(screen.getByText(/Los informes y las ejecuciones existentes se conservarán/)).toBeTruthy();
  expect(screen.getByRole("button", {name: "Confirmar eliminación"})).toBeTruthy();
  fireEvent.click(screen.getByRole("button", {name: "Cancelar"}));
  expect(fetchMock.mock.calls.some(([, options]) => options?.method === "DELETE")).toBe(false);
});


it("uses one editor for common values, repository overrides and restoring inheritance", async () => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {configurable: true, value: function(this: HTMLDialogElement) {this.setAttribute("open", "");}});
  const common = {id: "dead-code", title: "Código muerto", prompt: "Instrucciones comunes", agent: "reviewer", timeout_minutes: 30};
  const override = {...common, prompt: "Instrucciones de API", overridden: true};
  const fetchMock = vi.fn(async (input: string, options?: RequestInit) => ({ok: true, json: async () => input.includes("/branches") ? [{name: "main", sha: "a".repeat(40)}]
    : input.includes("/runs") ? [] : {available: true, agents: ["reviewer"], templates: [common, {...common, id: "corrections"}], repositories: [{name: "api", base_branch: "main", actions: [override]}]}}));
  vi.stubGlobal("fetch", fetchMock);
  render(<RepositoriesPage />);
  await screen.findByRole("heading", {name: "Código muerto"});
  expect(screen.queryByRole("heading", {name: "Prompts y agentes"})).toBeNull();
  expect(screen.queryByRole("button", {name: /Configurar correcciones/})).toBeNull();
  expect(screen.queryByRole("button", {name: "Editar tipo"})).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "Editar"}));
  expect((screen.getByRole("textbox", {name: "Instrucciones del análisis"}) as HTMLTextAreaElement).value).toBe("Instrucciones comunes");
  fireEvent.click(screen.getByRole("combobox", {name: "Aplicar a"}));
  fireEvent.click(screen.getByRole("option", {name: /Solo este repositorio/}));
  expect((screen.getByRole("textbox", {name: "Instrucciones del análisis"}) as HTMLTextAreaElement).value).toBe("Instrucciones de API");
  fireEvent.change(screen.getByRole("textbox", {name: "Instrucciones del análisis"}), {target: {value: "Cambios solo de API"}});
  fireEvent.click(screen.getByRole("button", {name: "Guardar tipo de análisis"}));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const saved = fetchMock.mock.calls.find(([url, options]) => url.endsWith("/templates") && options?.method === "PUT")!;
  expect(JSON.parse(String(saved[1]?.body))).toEqual({action: "dead-code", repository: "api", template: {prompt: "Cambios solo de API", agent: "reviewer", timeout_minutes: 30}});
  fireEvent.click(screen.getByRole("button", {name: "Editar"}));
  fireEvent.click(screen.getByRole("combobox", {name: "Aplicar a"}));
  fireEvent.click(screen.getByRole("option", {name: /Solo este repositorio/}));
  fireEvent.click(screen.getByRole("button", {name: "Usar valores comunes"}));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(fetchMock.mock.calls.some(([url, options]) => url.endsWith("/templates") && options?.body === JSON.stringify({action: "dead-code", repository: "api", template: null}))).toBe(true);
});


it("closes the analysis drawer on the backdrop while keeping interior clicks open", async () => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {configurable: true, value: function(this: HTMLDialogElement) {this.setAttribute("open", "");}});
  const action = {id: "dead-code", title: "Código muerto", prompt: "Inspect", agent: "reviewer", timeout_minutes: 30};
  vi.stubGlobal("fetch", vi.fn(async (input: string) => ({ok: true, json: async () => input.includes("/branches") ? [{name: "main", sha: "a".repeat(40)}] : input.includes("/runs") ? [] : {available: true, agents: ["reviewer"], templates: [action], repositories: [{name: "api", base_branch: "main", actions: [action]}]}})));
  render(<RepositoriesPage />);
  fireEvent.click(await screen.findByRole("button", {name: "Editar"}));
  const dialog = screen.getByRole("dialog", {name: "Editar tipo de análisis"});
  vi.spyOn(dialog, "getBoundingClientRect").mockReturnValue({left: 800, right: 1400, top: 0, bottom: 900} as DOMRect);
  fireEvent.click(dialog, {clientX: 850, clientY: 200});
  expect(screen.getByRole("dialog")).toBeTruthy();
  fireEvent.click(screen.getByRole("textbox", {name: "Instrucciones del análisis"}), {clientX: 900, clientY: 400});
  expect(screen.getByRole("dialog")).toBeTruthy();
  fireEvent.click(dialog, {clientX: 300, clientY: 200});
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.body.style.overflow).not.toBe("hidden");
});
