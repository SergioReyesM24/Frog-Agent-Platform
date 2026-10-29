// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiReference, CopyCode } from "./ApiReference";

afterEach(() => {cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks();});

it("copies the exact code and reports clipboard failure", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", {clipboard: {writeText}});
  render(<CopyCode code={'curl "$FROG_URL/frog/tasks"'} language="shell" />);
  fireEvent.click(screen.getByRole("button", {name: "Copiar código"}));
  await screen.findByText("Copiado");
  expect(writeText).toHaveBeenCalledWith('curl "$FROG_URL/frog/tasks"');
  writeText.mockRejectedValueOnce(new Error("denied"));
  fireEvent.click(screen.getByRole("button", {name: "Copiar código"}));
  await screen.findByText("No se pudo copiar");
});

it("expands installed operations and generates copyable inputs without sending requests", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", {clipboard: {writeText}});
  const fetchMock = vi.fn(async () => ({ok: true, json: async () => ({paths: {"/frog/tasks/{task_id}": {get: {summary: "Consultar tarea", parameters: [{name: "task_id", in: "path", required: true}]}}, "/frog/tasks": {post: {summary: "Crear tarea", requestBody: {content: {"application/json": {schema: {properties: {title: {type: "string", maxLength: 300}}, required: ["title"]}}}}, responses: {202: {description: "Accepted"}}}}}})}));
  vi.stubGlobal("fetch", fetchMock);
  const {container} = render(<ApiReference />);
  await screen.findByText("Crear tarea");
  const details = container.querySelectorAll("details");
  expect(details[0].open).toBe(false);
  fireEvent.click(screen.getByText("Crear tarea"));
  fireEvent.change(screen.getByRole("textbox", {name: /title/}), {target: {value: "Prueba 'segura'"}});
  fireEvent.click(screen.getAllByRole("button", {name: "Copiar código", hidden: true})[1]);
  await waitFor(() => expect(writeText).toHaveBeenCalled());
  expect(writeText.mock.calls[0][0]).toContain('curl -X POST "$FROG_URL/frog/tasks"');
  expect(writeText.mock.calls[0][0]).toContain("Prueba '\\''segura'\\''");
  expect(fetchMock).toHaveBeenCalledTimes(1);
});
