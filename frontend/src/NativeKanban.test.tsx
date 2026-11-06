// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { RunsPage } from "./RunsPage";

const dialogMethods = ["showModal", "close"] as const;
const originalDialog = dialogMethods.map(name => Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, name));
beforeEach(() => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {configurable: true, value: function(this: HTMLDialogElement) {this.setAttribute("open", "");}});
  Object.defineProperty(HTMLDialogElement.prototype, "close", {configurable: true, value: function(this: HTMLDialogElement) {this.removeAttribute("open"); this.dispatchEvent(new Event("close"));}});
});
afterEach(() => {
  dialogMethods.forEach((name, index) => {const descriptor = originalDialog[index]; if (descriptor) Object.defineProperty(HTMLDialogElement.prototype, name, descriptor); else Reflect.deleteProperty(HTMLDialogElement.prototype, name);});
});
afterEach(() => {cleanup(); vi.unstubAllGlobals(); window.history.replaceState(null, "", "/runs"); localStorage.clear();});
it("adds authorized native cards and keeps authentication on in-page detail navigation", async () => {
  window.history.replaceState(null, "", "/runs"); localStorage.clear();
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({ok: true, json: async () => {
    if (url === "/api/documentation/native-tasks") return {native_enabled: true};
    if (url === "/api/tasks/options") return {repositories: ["api"], workflows: ["change"]};
    if (url === "/api/tasks") return {current: [{execution_id: "ex_1", source: "native_api", work_item_id: "nt_1", title: "Native pagination", repository_key: "api", status: "QUEUED", created_at: "2026-10-28T10:00:00Z"}], recent: []};
    if (url === "/api/runs") return {current: [], recent: []};
    if (url === "/api/workspaces") return [];
    if (url === "/api/executions/ex_1") return {execution_id: "ex_1", source: "native_api", title: "Native pagination", execution_status: "QUEUED"};
    return {status: "ok"};
  }})));
  render(<RunsPage />);
  fireEvent.click(screen.getByRole("button", {name: "Kanban"}));
  await waitFor(() => expect((screen.getByRole("button", {name: "Nueva tarea"}) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", {name: "Nueva tarea"}));
  const card = await screen.findByRole("link", {name: /Native pagination/});
  fireEvent.click(card);
  await screen.findByRole("heading", {name: /Detalle de ejecución/});
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url, init]) => url === "/api/executions/ex_1" && init?.credentials === "same-origin" && !(init?.headers as Record<string,string>)?.Authorization)).toBe(true));
  expect(window.location.href).not.toContain("secret");
  expect(screen.queryByLabelText("Token de cliente nativo")).toBeNull();
});
