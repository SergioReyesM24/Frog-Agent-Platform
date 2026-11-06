// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { TaskLauncher } from "./TaskLauncher";

const dialogMethods = ["showModal", "close"] as const;
const originalDialog = dialogMethods.map(name => Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, name));
beforeEach(() => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {configurable: true, value: function(this: HTMLDialogElement) {this.setAttribute("open", "");}});
  Object.defineProperty(HTMLDialogElement.prototype, "close", {configurable: true, value: function(this: HTMLDialogElement) {this.removeAttribute("open"); this.dispatchEvent(new Event("close"));}});
});
afterEach(() => {
  dialogMethods.forEach((name, index) => {const descriptor = originalDialog[index]; if (descriptor) Object.defineProperty(HTMLDialogElement.prototype, name, descriptor); else Reflect.deleteProperty(HTMLDialogElement.prototype, name);});
});
afterEach(() => {cleanup(); vi.unstubAllGlobals();});

it.each(["local", "docker", "kubernetes"])("uses the Frog session and retries uncertain admission with the same key on %s", async (runtime) => {
  const onAccessChange = vi.fn(), onCreated = vi.fn();
  let unavailable = true;
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url === "/api/documentation/native-tasks") return {ok: true, json: async () => ({native_enabled: true, task_runtime_backend: runtime})};
    if (url === "/api/tasks/options") return {ok: true, json: async () => ({repositories: ["api"], workflows: ["change"]})};
    return {ok: !unavailable, status: unavailable ? 503 : 202, json: async () => ({task_id: "nt_1", execution_id: "ex_1", status: "QUEUED"})};
  }));
  render(<TaskLauncher onAccessChange={onAccessChange} onCreated={onCreated} />);
  await waitFor(() => expect((screen.getByRole("button", {name: "Nueva tarea"}) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", {name: "Nueva tarea"}));
  await screen.findByLabelText("Título de la tarea");
  expect(screen.queryByLabelText("Token de cliente nativo")).toBeNull();
  expect(onAccessChange).toHaveBeenCalledWith(true);
  fireEvent.change(screen.getByLabelText("Título de la tarea"), {target: {value: "Fix pagination"}});
  fireEvent.change(screen.getByLabelText("Instrucciones"), {target: {value: "Add tests"}});
  fireEvent.click(screen.getByRole("button", {name: "Lanzar tarea"}));
  await screen.findByText(/HTTP 503/);
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect((screen.getByLabelText("Título de la tarea") as HTMLInputElement).value).toBe("Fix pagination");
  fireEvent.click(screen.getByRole("button", {name: "Cancelar"}));
  fireEvent.click(screen.getByRole("button", {name: "Nueva tarea"}));
  expect((screen.getByLabelText("Instrucciones") as HTMLTextAreaElement).value).toBe("Add tests");
  fireEvent(screen.getByRole("dialog"), new Event("close"));
  expect(screen.getByRole("dialog")).toBeTruthy();
  const first = vi.mocked(fetch).mock.calls.find(([url]) => url === "/api/tasks")![1] as RequestInit;
  expect(first.headers).not.toHaveProperty("Authorization");
  expect(first.credentials).toBe("same-origin");
  expect(first.body).not.toContain("native-secret");
  unavailable = false;
  fireEvent.click(screen.getByRole("button", {name: "Lanzar tarea"}));
  await waitFor(() => expect(onCreated).toHaveBeenCalledWith({task_id: "nt_1", execution_id: "ex_1", status: "QUEUED"}));
  const submissions = vi.mocked(fetch).mock.calls.filter(([url]) => url === "/api/tasks");
  expect(submissions).toHaveLength(2);
  expect((submissions[0][1] as RequestInit).headers).toEqual((submissions[1][1] as RequestInit).headers);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.body.style.overflow).not.toBe("hidden");
  fireEvent.click(screen.getByRole("button", {name: "Nueva tarea"}));
  expect((screen.getByLabelText("Título de la tarea") as HTMLInputElement).value).toBe("");
  fireEvent.click(screen.getByRole("button", {name: "Cancelar"}));
  expect(screen.queryByLabelText("Instrucciones")).toBeNull();
});

it("explains disabled native admission without offering an unconfigured launch", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ok: true, json: async () => ({native_enabled: false})})));
  render(<TaskLauncher onAccessChange={vi.fn()} onCreated={vi.fn()} />);
  await screen.findByText(/La creación de tareas desde el tablero está desactivada/);
  expect(screen.queryByRole("button", {name: "Nueva tarea"})).toBeNull();
  expect(screen.getByRole("link", {name: /Ver requisitos de activación/}).getAttribute("href")).toBe("/docs#native-task-setup");
  expect(screen.queryByRole("link", {name: /Configurar API/})).toBeNull();
  expect(screen.queryByRole("button", {name: "Lanzar tarea"})).toBeNull();
});

it("explains disabled Kubernetes admission without claiming runtime incompatibility", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ok: true, json: async () => ({native_enabled: false, task_runtime_backend: "kubernetes"})})));
  render(<TaskLauncher onAccessChange={vi.fn()} onCreated={vi.fn()} />);
  await screen.findByText("La creación de tareas desde el tablero está desactivada");
  expect(screen.getByText(/Admite runtime local, Docker y Kubernetes/)).toBeTruthy();
  expect(screen.getByRole("link", {name: /Ir a Repositorios/}).getAttribute("href")).toBe("/repositories");
  expect(screen.queryByRole("link", {name: /Configurar API/})).toBeNull();
  expect(screen.queryByText("Pendiente de configurar")).toBeNull();
  expect(vi.mocked(fetch)).toHaveBeenCalledTimes(1);
});

it("offers the existing Frog login when its session is absent without asking for an API token", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({ok: url.includes("documentation"), status: url.includes("documentation") ? 200 : 401, json: async () => ({native_enabled: true})})));
  render(<TaskLauncher onAccessChange={vi.fn()} onCreated={vi.fn()} />);
  await waitFor(() => expect((screen.getByRole("button", {name: "Nueva tarea"}) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", {name: "Nueva tarea"}));
  const login = await screen.findByRole("link", {name: "Iniciar sesión en Frog"});
  expect(login.getAttribute("href")).toBe("/admin/login?next=/runs");
  expect(screen.queryByLabelText("Token de cliente nativo")).toBeNull();
  expect(screen.queryByRole("button", {name: "Lanzar tarea"})).toBeNull();
});
