// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { TaskLauncher } from "./TaskLauncher";

afterEach(() => {cleanup(); vi.unstubAllGlobals();});

it("connects with the native token and reuses its key after an uncertain admission", async () => {
  const onToken = vi.fn(), onCreated = vi.fn();
  let unavailable = true;
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url === "/api/documentation/native-tasks") return {ok: true, json: async () => ({native_enabled: true})};
    if (url === "/api/tasks/options") return {ok: true, json: async () => ({repositories: ["api"], workflows: ["change"]})};
    return {ok: !unavailable, status: unavailable ? 503 : 202, json: async () => ({task_id: "nt_1", execution_id: "ex_1", status: "QUEUED"})};
  }));
  const {rerender} = render(<TaskLauncher token="" onToken={onToken} onCreated={onCreated} />);
  await waitFor(() => expect((screen.getByRole("button", {name: "Nueva tarea"}) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", {name: "Nueva tarea"}));
  fireEvent.change(screen.getByLabelText("Token de cliente nativo"), {target: {value: "native-secret"}});
  fireEvent.click(screen.getByRole("button", {name: "Conectar cliente"}));
  await waitFor(() => expect(onToken).toHaveBeenCalledWith("native-secret"));
  rerender(<TaskLauncher token="native-secret" onToken={onToken} onCreated={onCreated} />);
  fireEvent.change(screen.getByLabelText("Título de la tarea"), {target: {value: "Fix pagination"}});
  fireEvent.change(screen.getByLabelText("Instrucciones"), {target: {value: "Add tests"}});
  fireEvent.click(screen.getByRole("button", {name: "Lanzar tarea"}));
  await screen.findByText(/Admisión temporalmente/);
  const first = vi.mocked(fetch).mock.calls.find(([url]) => url === "/api/tasks")![1] as RequestInit;
  expect(first.headers).toMatchObject({Authorization: "Bearer native-secret"});
  expect(first.body).not.toContain("native-secret");
  unavailable = false;
  fireEvent.click(screen.getByRole("button", {name: "Lanzar tarea"}));
  await waitFor(() => expect(onCreated).toHaveBeenCalledWith({task_id: "nt_1", execution_id: "ex_1", status: "QUEUED"}));
  const submissions = vi.mocked(fetch).mock.calls.filter(([url]) => url === "/api/tasks");
  expect(submissions).toHaveLength(2);
  expect((submissions[0][1] as RequestInit).headers).toEqual((submissions[1][1] as RequestInit).headers);
  expect((screen.getByLabelText("Título de la tarea") as HTMLInputElement).value).toBe("");
  fireEvent.click(screen.getByRole("button", {name: "Desconectar cliente"}));
  expect(onToken).toHaveBeenLastCalledWith("");
});

it("explains disabled native admission without offering an unconfigured launch", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ok: true, json: async () => ({native_enabled: false})})));
  render(<TaskLauncher token="" onToken={vi.fn()} onCreated={vi.fn()} />);
  await screen.findByText(/La API nativa no está configurada/);
  expect((screen.getByRole("button", {name: "Nueva tarea"}) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.queryByRole("button", {name: "Lanzar tarea"})).toBeNull();
});
