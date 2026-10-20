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
