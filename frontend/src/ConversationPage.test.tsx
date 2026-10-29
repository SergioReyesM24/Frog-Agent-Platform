// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConversationPage } from "./ConversationPage";

class ConversationStream extends EventTarget {
  static current: ConversationStream;
  onopen?: () => void;
  onerror?: () => void;
  close = vi.fn();
  constructor() { super(); ConversationStream.current = this; }
  snapshot(value: object) { this.dispatchEvent(new MessageEvent("conversation", { data: JSON.stringify(value) })); }
}

const ready = { id: "session-1", provider: "codex_cli", work_item: "TASK-1", branch: "agent/TASK-1", status: "SUCCESS",
  resume_available: true, messages: [{ id: 1, role: "user", content: "Initial request", execution_id: "execution-1" },
    { id: 2, role: "assistant", content: "Implemented the change", execution_id: "execution-1" }],
  executions: [{ execution_id: "execution-1", runtime_backend: "docker", status: "SUCCESS", validation_status: "PASS" }], activity: [] };

let fetchMock: ReturnType<typeof vi.fn>;
beforeEach(() => {
  vi.stubGlobal("EventSource", ConversationStream);
  fetchMock = vi.fn(async () => ({ ok: true, json: async () => ready }));
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("ConversationPage", () => {
  it("loads durable user and agent messages and links execution details", async () => {
    render(<ConversationPage sessionId="session-1" />);
    expect(await screen.findByText("Initial request")).toBeTruthy();
    expect(screen.getByText("Implemented the change")).toBeTruthy();
    expect(screen.getAllByRole("link", { name: /Ver ejecución/ })[0].getAttribute("href")).toContain("execution_id=execution-1");
    expect(screen.getByText("Console · logs y resultados")).toBeTruthy();
    expect(screen.getByRole("region", { name: "Actividad y ejecuciones" }).tabIndex).toBe(0);
  });

  it("posts the follow-up and disables repeated sends while pending", async () => {
    render(<ConversationPage sessionId="session-1" />);
    const input = await screen.findByLabelText("Continúa la conversación") as HTMLTextAreaElement;
    await waitFor(() => expect(input.disabled).toBe(false));
    fireEvent.change(input, { target: { value: "Handle NaN" } });
    let complete!: (value: object) => void;
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { complete = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: "Enviar mensaje" }));
    expect((screen.getByRole("button", { name: "Reanudando…" }) as HTMLButtonElement).disabled).toBe(true);
    expect(fetchMock.mock.calls[1][0]).toBe("/api/agent-sessions/session-1/messages");
    const options = fetchMock.mock.calls[1][1] as RequestInit;
    expect(options.method).toBe("POST");
    expect(JSON.parse(options.body as string)).toEqual({ message: "Handle NaN" });
    await act(async () => { complete({ ok: true, json: async () => ({ status: "QUEUED" }) }); });
    await waitFor(() => expect(input.value).toBe(""));
  });

  it("disables the composer for a running turn received through SSE", async () => {
    render(<ConversationPage sessionId="session-1" />);
    await screen.findByText("Implemented the change");
    act(() => ConversationStream.current.snapshot({ ...ready, active_execution_id: "execution-2",
      status: "RUNNING", resume_available: false, resume_unavailable_reason: "execution_active" }));
    expect((screen.getByLabelText("Continúa la conversación") as HTMLTextAreaElement).disabled).toBe(true);
    expect(screen.getByText("El agente está ejecutando el turno…")).toBeTruthy();
  });

  it("shows incompatible provider versions and failed execution messages", async () => {
    fetchMock.mockResolvedValueOnce({ ok: true, json: async () => ({ ...ready, resume_available: false,
      resume_unavailable_reason: "provider_version_incompatible", messages: [{ ...ready.messages[1], execution_status: "FAILED" }] }) });
    render(<ConversationPage sessionId="session-1" />);
    expect(await screen.findByText("La versión del proveedor no es compatible con el checkpoint guardado.")).toBeTruthy();
    expect(screen.getByText("FAILED")).toBeTruthy();
    expect((screen.getByLabelText("Continúa la conversación") as HTMLTextAreaElement).disabled).toBe(true);
  });

  it("refreshes durable state after reconnect and closes its stream on navigation", async () => {
    const view = render(<ConversationPage sessionId="session-1" />);
    await screen.findByText("Implemented the change");
    fetchMock.mockResolvedValueOnce({ ok: true, json: async () => ({ ...ready, messages: [...ready.messages,
      { id: 3, role: "assistant", content: "Recovered after restart", execution_id: "execution-2" }] }) });
    act(() => ConversationStream.current.onopen?.());
    expect(await screen.findByText("Recovered after restart")).toBeTruthy();
    const source = ConversationStream.current;
    view.unmount();
    expect(source.close).toHaveBeenCalledOnce();
  });

  it("shows backend availability reasons and HTTP errors without losing the draft", async () => {
    render(<ConversationPage sessionId="session-1" />);
    await screen.findByText("Implemented the change");
    const input = screen.getByLabelText("Continúa la conversación") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "Keep my draft" } });
    fetchMock.mockResolvedValueOnce({ ok: false, json: async () => ({ detail: "Execution already active" }) });
    fireEvent.click(screen.getByRole("button", { name: "Enviar mensaje" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Execution already active");
    expect(input.value).toBe("Keep my draft");
    act(() => ConversationStream.current.snapshot({ ...ready, resume_available: false, resume_unavailable_reason: "checkpoint_missing" }));
    expect(screen.getByText("No se guardó el estado de Codex. Esta conversación no se puede reanudar; puedes volver a lanzar la tarea desde el tracker.")).toBeTruthy();
    expect(input.disabled).toBe(true);
  });
});
