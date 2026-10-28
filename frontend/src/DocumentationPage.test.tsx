// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DocumentationPage } from "./DocumentationPage";

afterEach(() => {cleanup(); vi.unstubAllGlobals();});
it("renders the bundled version, examples and matching schema without an external documentation service", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ok: true, json: async () => ({contract_version: "1", repository: {revision: "abc123", modified: true}, document_sha256: "doc-hash", markdown: "## Crear tarea\n\n`POST /api/tasks`\n\n<script>unsafe()</script>", request_schema: {type: "object"}, native_enabled: true})})));
  render(<DocumentationPage />);
  await screen.findByRole("heading", {name: "Crear tarea"});
  expect(screen.getByText("abc123")).toBeTruthy();
  expect(screen.getByText(/Cambios locales sin confirmar/)).toBeTruthy();
  expect(screen.getByRole("link", {name: /Descargar OpenAPI/}).getAttribute("href")).toBe("/api/documentation/native-tasks/openapi.json");
  expect(document.querySelector("script")).toBeNull();
  expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/documentation/native-tasks");
});
