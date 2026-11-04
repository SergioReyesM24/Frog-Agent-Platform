// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ChangeEvaluationPanel } from "./ChangeEvaluationPanel";

afterEach(() => {cleanup(); vi.unstubAllGlobals();});

it("previews the PR before admitting frozen criteria and reuses the request id after a retry", async () => {
  const requests: any[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      requests.push(JSON.parse(String(init.body)));
      return {ok: false, json: async () => ({detail: "Respuesta temporalmente no disponible"})};
    }
    return {ok: true, json: async () => input.includes("/options") ? {environments: [{id: "candidate", url: "http://application:8080", timeout_minutes: 15}]} : input.includes("/preview") ? {title: "Cambiar umbral", url: "https://github.com/org/app/pull/3", description: "Umbral de cinco unidades", head_sha: "a".repeat(40), base_sha: "b".repeat(40), changed_files: ["app.py"]} : []};
  }));
  render(<ChangeEvaluationPanel repository="app" initialPr="3" close={() => {}} />);
  await screen.findByRole("button", {name: "Consultar cambio"});
  expect(screen.queryByRole("button", {name: "Lanzar evaluación"})).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "Consultar cambio"}));
  await screen.findByText("Cambiar umbral");
  fireEvent.change(screen.getByLabelText(/Criterios de aceptación/), {target: {value: "Con cinco unidades exige justificación\nCon cuatro es opcional"}});
  fireEvent.click(screen.getByRole("button", {name: "Lanzar evaluación"}));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", {name: "Lanzar evaluación"}));
  await waitFor(() => expect(requests).toHaveLength(2));
  expect(requests[0]).toEqual(requests[1]);
  expect(requests[0].expected_head_sha).toBe("a".repeat(40));
  expect(requests[0].criteria.map((item: any) => item.id)).toEqual(["AC01", "AC02"]);
});

it("shows an explicit empty configuration state", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: string) => ({ok: true, json: async () => input.includes("/options") ? {environments: []} : []})));
  render(<ChangeEvaluationPanel repository="app" close={() => {}} />);
  await screen.findByText(/todavía no tiene entornos/);
  expect(screen.queryByRole("button", {name: "Lanzar evaluación"})).toBeNull();
});

it("starts a new explicit attempt after a terminal evaluation without changing the criteria", async () => {
  const requests: any[] = [];
  const snapshot = {title: "Cambiar umbral", url: "https://github.com/org/app/pull/3", description: "Umbral de cinco unidades", head_sha: "a".repeat(40), base_sha: "b".repeat(40), changed_files: ["app.py"]};
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body)); requests.push(body);
      return {ok: true, json: async () => ({...body, created_at: new Date().toISOString(), status: "COMPLETED", outcome: "PASS", pr: snapshot, input: {head_sha: snapshot.head_sha, environment: {id: "candidate", url: "http://application:8080"}, criteria: body.criteria}, criteria_hash: "hash", revision_current: true, error: null, report: null, result: null, execution: null})};
    }
    return {ok: true, json: async () => input.includes("/options") ? {environments: [{id: "candidate", url: "http://application:8080", timeout_minutes: 15}]} : input.includes("/preview") ? snapshot : []};
  }));
  render(<ChangeEvaluationPanel repository="app" initialPr="3" close={() => {}} />);
  fireEvent.click(await screen.findByRole("button", {name: "Consultar cambio"}));
  await screen.findByText("Cambiar umbral");
  fireEvent.change(screen.getByLabelText(/Criterios de aceptación/), {target: {value: "Exige justificación con cinco unidades"}});
  fireEvent.click(screen.getByRole("button", {name: "Lanzar evaluación"}));
  fireEvent.click(await screen.findByRole("button", {name: "Preparar nueva evaluación"}));
  fireEvent.click(screen.getByRole("button", {name: "Lanzar evaluación"}));
  await waitFor(() => expect(requests).toHaveLength(2));
  expect(requests[0].id).not.toBe(requests[1].id);
  expect(requests[0].criteria).toEqual(requests[1].criteria);
});
