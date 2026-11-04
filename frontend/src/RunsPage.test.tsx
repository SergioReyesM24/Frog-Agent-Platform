// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RunsPage } from "./RunsPage";

beforeEach(() => {
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/runs");
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const body = url === "/api/health" ? { status: "ok" }
      : url === "/api/runs" ? { current: [], recent: [] } : [];
    return { ok: true, json: async () => body };
  }));
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Conversation navigation", () => {
  it.each([false, true])("lets the browser open conversations when native access is %s", async nativeAccess => {
    window.history.replaceState(null, "", "/runs?execution_id=execution-1");
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url === "/api/documentation/native-tasks" ? {native_enabled: nativeAccess}
        : url === "/api/tasks/options" ? {repositories: ["api"], workflows: ["change"]}
        : url === "/api/executions/execution-1" ? {execution_id: "execution-1", agent_session_id: "session-1", runtime_backend: "docker", execution_status: "FAILED"}
        : url === "/api/runs" || url === "/api/tasks" ? {current: [], recent: []}
        : url === "/api/health" ? {status: "ok"} : [];
      return {ok: true, json: async () => body};
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<RunsPage />);
    const link = await screen.findByRole("link", {name: /Continue conversation/});
    if (nativeAccess) await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url) === "/api/tasks")).toBe(true));
    expect(link.getAttribute("href")).toBe("/runs?session_id=session-1");

    let intercepted: boolean | undefined;
    // Observe after React handles the click, then suppress jsdom's unsupported navigation.
    const observeNavigation = (event: Event) => {
      intercepted = event.defaultPrevented;
      event.preventDefault();
    };
    document.addEventListener("click", observeNavigation, {once: true});
    fireEvent.click(link);

    expect(intercepted).toBe(false);
    expect(window.location.search).toBe("?execution_id=execution-1");
    expect(screen.getByRole("heading", {name: /Detalle de ejecución/})).toBeTruthy();
  });
});

describe("RunsPage filters", () => {
  it("updates and restores work type and grouping through the labeled selects", () => {
    const page = render(<RunsPage />);
    fireEvent.click(screen.getByRole("combobox", {name: "Tipo de trabajo"}));
    fireEvent.click(screen.getByRole("option", {name: "Tickets"}));
    fireEvent.click(screen.getByRole("combobox", {name: "Agrupar por"}));
    fireEvent.click(screen.getByRole("option", {name: "Ticket o PR"}));
    const params = new URLSearchParams(window.location.search);
    expect(params.get("activity")).toBe("tickets");
    expect(params.get("view")).toBe("grouped");

    page.unmount();
    window.history.replaceState(null, "", "/runs");
    render(<RunsPage />);
    expect((screen.getByRole("combobox", {name: "Tipo de trabajo"}) as HTMLInputElement).value).toBe("Tickets");
    expect((screen.getByRole("combobox", {name: "Agrupar por"}) as HTMLInputElement).value).toBe("Ticket o PR");
  });

  it("makes each kanban card list independently accessible by keyboard", () => {
    render(<RunsPage />);
    const columns = screen.getAllByRole("region", {name: /^Tarjetas:/});
    expect(columns).toHaveLength(5);
    expect(columns.every(column => column.tabIndex === 0)).toBe(true);
  });

  it("restores date filters after navigating away and returning to runs", () => {
    const page = render(<RunsPage />);
    fireEvent.click(screen.getByRole("combobox", {name: "Fecha"}));
    fireEvent.click(screen.getByRole("option", {name: "Rango de fechas"}));
    fireEvent.change(screen.getByLabelText("Desde"), { target: { value: "2026-10-01" } });
    fireEvent.change(screen.getByLabelText("Hasta"), { target: { value: "2026-10-12" } });

    page.unmount();
    window.history.replaceState(null, "", "/repositories");
    window.history.replaceState(null, "", "/runs");
    render(<RunsPage />);

    expect((screen.getByLabelText("Fecha") as HTMLInputElement).value).toBe("Rango de fechas");
    expect((screen.getByLabelText("Desde") as HTMLInputElement).value).toBe("2026-10-01");
    expect((screen.getByLabelText("Hasta") as HTMLInputElement).value).toBe("2026-10-12");
  });
});

describe("Repository analysis cards", () => {
  const analysis = {
    source: "repository_action", connection_id: "service", repository: "service",
    external_id: "dead-code-job", issue_key: "dead-code-job", workflow_run_id: 42,
    display_name: "Detección de código muerto", status: "SUCCESS", workflow_status: "SUCCESS",
    started_at: "2026-10-27T10:00:00Z", finished_at: "2026-10-27T10:01:00Z",
  };
  function snapshot(recent: Record<string, unknown>[]) {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => ({ok: true, json: async () =>
      String(input) === "/api/health" ? {status: "ok"} : String(input) === "/api/runs" ? {current: [], recent} : [],
    })));
  }

  it.each(["external_id", "issue_key"])("opens completed analysis reports without an execution ID using %s", async identityField => {
    const run = {...analysis, external_id: undefined, issue_key: undefined, [identityField]: "dead-code-job"};
    snapshot([run]);
    render(<RunsPage />);
    await screen.findByText(analysis.display_name);
    const card = screen.getByRole("link", {name: /Detección de código muerto/});
    expect(card.getAttribute("href")).toBe("/repositories?repository=service&job=dead-code-job");
  });

  it("keeps links to durable execution details and their board filters", async () => {
    window.history.replaceState(null, "", "/runs?activity=audits&repository=service");
    snapshot([{...analysis, execution_id: "execution-42"}]);
    render(<RunsPage />);
    const card = await screen.findByRole("link", {name: /Detección de código muerto/});
    const url = new URL(card.getAttribute("href")!, window.location.origin);
    expect(url.pathname).toBe("/runs");
    expect(Object.fromEntries(url.searchParams)).toEqual({execution_id: "execution-42", source: "repository_action", connection_id: "service", activity: "audits", repository: "service"});
  });

  it("opens each report or execution in grouped history", async () => {
    window.history.replaceState(null, "", "/runs?view=grouped");
    snapshot([analysis, {...analysis, execution_id: "execution-43", workflow_run_id: 43, started_at: "2026-10-27T11:00:00Z"}]);
    render(<RunsPage />);
    const title = await screen.findByText(analysis.display_name);
    fireEvent.click(title.closest("summary")!);
    const links = screen.getAllByRole("link").map(link => link.getAttribute("href"));
    expect(links).toContain("/repositories?repository=service&job=dead-code-job");
    expect(links.some(href => href?.startsWith("/runs?execution_id=execution-43&"))).toBe(true);
  });
});


describe("Execution detail presentation", () => {
  it("keeps technical metadata collapsed and loads logs on demand", async () => {
    window.history.replaceState(null, "", "/runs?execution_id=analysis-1");
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url === "/api/executions/analysis-1" ? {execution_id: "analysis-1", title: "Análisis de seguridad", repository: "api", current_agent: "codex", execution_status: "SUCCESS", runtime_id: "internal-runtime", started_at: "2026-10-30T10:00:00Z", finished_at: "2026-10-30T10:01:00Z"}
        : url.endsWith("/logs") ? {execution_id: "analysis-1", steps: [{step_id: "analyze", status: "SUCCESS", stdout: "Checking repository", stderr: "Process diagnostic"}]}
        : url === "/api/runs" ? {current: [], recent: []}
        : url === "/api/health" ? {status: "ok"} : [];
      return {ok: true, json: async () => body};
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<RunsPage />);
    await screen.findByRole("heading", {name: "Análisis de seguridad"});
    expect(screen.getByText("Detalles técnicos y pasos").closest("details")?.open).toBe(false);
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/logs"))).toBe(false);
    fireEvent.click(screen.getByRole("button", {name: "Mostrar logs"}));
    await screen.findByText("Checking repository");
    expect(screen.getByText("Diagnóstico del proceso").closest("details")?.open).toBe(false);
    fireEvent.click(screen.getByRole("button", {name: "Ocultar logs"}));
    expect(screen.queryByText("Checking repository")).toBeNull();
  });
});
