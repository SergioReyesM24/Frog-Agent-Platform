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
  vi.stubGlobal("fetch", vi.fn(async (input: string) => ({ok: true, json: async () => input.includes("/runs") ? [] : {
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

it.each(["button", "backdrop", "escape"])("closes a linked report with %s without reopening it", async method => {
  window.history.replaceState(null, "", "/repositories?repository=api&job=dead-code-job&keep=filter");
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = vi.fn(() => "blob:report");
    static revokeObjectURL = vi.fn();
  });
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {configurable: true, value: function (this: HTMLDialogElement) { this.setAttribute("open", ""); }});
  Object.defineProperty(HTMLDialogElement.prototype, "close", {configurable: true, value: function (this: HTMLDialogElement) { this.removeAttribute("open"); this.dispatchEvent(new Event("close")); }});
  vi.stubGlobal("fetch", vi.fn(async (input: string) => ({ok: true, json: async () => input.endsWith("/runs/dead-code-job")
    ? {id: "dead-code-job", repository: "api", title: "Código muerto", status: "SUCCESS", action: "dead-code", report: "# Informe", base_branch: "main"}
    : input.includes("/runs") ? [] : {available: true, templates: [], agents: [], repositories: [{name: "api", base_branch: "main", actions: []}]},
  })));
  render(<RepositoriesPage />);
  const dialog = await screen.findByRole("dialog");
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
