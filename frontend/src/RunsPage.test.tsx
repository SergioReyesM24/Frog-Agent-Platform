// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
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

describe("RunsPage filters", () => {
  it("restores date filters after navigating away and returning to runs", () => {
    const page = render(<RunsPage />);
    fireEvent.change(screen.getByLabelText("Fecha"), { target: { value: "range" } });
    fireEvent.change(screen.getByLabelText("Desde"), { target: { value: "2026-10-01" } });
    fireEvent.change(screen.getByLabelText("Hasta"), { target: { value: "2026-10-12" } });

    page.unmount();
    window.history.replaceState(null, "", "/repositories");
    window.history.replaceState(null, "", "/runs");
    render(<RunsPage />);

    expect((screen.getByLabelText("Fecha") as HTMLSelectElement).value).toBe("range");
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
