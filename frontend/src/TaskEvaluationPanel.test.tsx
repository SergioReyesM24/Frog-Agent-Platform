// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, waitFor} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {TaskEvaluationPanel} from "./TaskEvaluationPanel";

afterEach(() => {cleanup(); vi.unstubAllGlobals();});
const plan = {trigger: "manual", environment: "candidate", task_context: "Objetivo del ticket", criteria: [{id: "AC01", description: "El recibo es visible"}], criteria_hash: "fixed"};
it("evaluates the saved task without resubmitting or editing its original criteria", async () => {
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => ({ok: true, json: async () => init?.method === "POST" ? {id: "evaluation", status: "WAITING_FOR_ENVIRONMENT", outcome: null, error: null, report: null, input: {head_sha: "a".repeat(40)}} : {repository: "app", task_status: "SUCCESS", plan, pull_request: {url: "https://github.test/pr/3"}, environments: [{id: "candidate", url: "https://preview.test"}], evaluation: null}}));
  vi.stubGlobal("fetch", fetcher);
  render(<TaskEvaluationPanel executionId="original-execution" />);
  await screen.findByRole("button", {name: "Evaluar esta tarea"});
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByText("El recibo es visible", {exact: false})).toBeTruthy();
  fireEvent.click(screen.getByRole("button", {name: "Evaluar esta tarea"}));
  await screen.findByText("Esperando al despliegue del cambio");
  const post = fetcher.mock.calls.find(([, init]) => init?.method === "POST");
  expect(post?.[0]).toBe("/api/change-evaluations/tasks/original-execution?environment=candidate");
  expect(post?.[1]?.body).toBeUndefined();
});
it("shows automatic policy without asking the user to launch evaluation", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ok: true, json: async () => ({task_status: "RUNNING", plan: {...plan, trigger: "pull_request"}, environments: [], pull_request: null, evaluation: null})})));
  render(<TaskEvaluationPanel executionId="original-execution" />);
  await screen.findByText(/Evaluación automática solicitada/);
  expect(screen.queryByRole("button", {name: "Evaluar esta tarea"})).toBeNull();
  expect(screen.getByText(/Esperando a que la tarea termine/)).toBeTruthy();
});
it("explains failed authenticated reads without inventing an evaluation", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ok: false, status: 401})));
  render(<TaskEvaluationPanel executionId="original-execution" />);
  await screen.findByText(/Inicia sesión como administrador/);
  expect(screen.queryByRole("button", {name: "Evaluar esta tarea"})).toBeNull();
});
