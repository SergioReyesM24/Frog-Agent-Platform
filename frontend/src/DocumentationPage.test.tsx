// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DocumentationPage } from "./DocumentationPage";

afterEach(() => {cleanup(); vi.unstubAllGlobals();});
it("renders the bundled version, examples and matching schema without an external documentation service", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ok: true, json: async () => ({contract_version: "1", repository: {revision: "abc123", modified: true}, document_sha256: "doc-hash", markdown: "## Crear tarea\n\n`POST /api/tasks`\n\n<script>unsafe()</script>", request_schema: {type: "object"}, native_enabled: true})})));
  render(<DocumentationPage />);
  await screen.findByRole("heading", {name: "Crear tarea"});
  expect(screen.getByTitle("abc123")).toBeTruthy();
  expect(screen.getByText(/Cambios locales sin confirmar/)).toBeTruthy();
  expect(screen.getByRole("link", {name: /Descargar OpenAPI/}).getAttribute("href")).toBe("/api/documentation/native-tasks/openapi.json");
  expect(document.querySelector("script")).toBeNull();
  expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/documentation/native-tasks");
});

it("shows readable fields first and lets users switch to and copy the JSON schema", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  const original = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  Object.defineProperty(navigator, "clipboard", {configurable: true, value: {writeText}});
  try {
    const schema = {type: "object", properties: {title: {type: "string", minLength: 1, maxLength: 300}}, required: ["title"]};
    vi.stubGlobal("fetch", vi.fn(async () => ({ok: true, json: async () => ({contract_version: "1", repository: {revision: "a".repeat(40), modified: false}, document_sha256: "hash", markdown: "## Crear tarea\nTexto", request_schema: schema, native_enabled: false})})));
    render(<DocumentationPage />);
    await screen.findByRole("heading", {name: "Body de creación"});
    expect(screen.getByText("title")).toBeTruthy();
    expect(screen.getByText("Obligatorio")).toBeTruthy();
    expect(screen.getByText(/Máximo 300 caracteres/)).toBeTruthy();
    expect(screen.queryByRole("button", {name: "Copiar esquema"})).toBeNull();
    fireEvent.click(screen.getByRole("button", {name: "JSON"}));
    fireEvent.click(screen.getByRole("button", {name: "Copiar esquema"}));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(JSON.stringify(schema, null, 2)));
    await screen.findByText("Copiado");
    expect(screen.getByRole("navigation", {name: "En esta guía"})).toBeTruthy();
  } finally {
    if (original) Object.defineProperty(navigator, "clipboard", original);
    else Reflect.deleteProperty(navigator, "clipboard");
  }
});
