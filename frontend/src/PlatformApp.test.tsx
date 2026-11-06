// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { PlatformApp } from "./PlatformApp";

vi.mock("./RunsPage", () => ({
  RunsPage: () => <h1>Ejecuciones de prueba</h1>,
}));
vi.mock("./RepositoriesPage", () => ({ RepositoriesPage: () => null }));
vi.mock("./DocumentationPage", () => ({ DocumentationPage: () => null }));
vi.mock("./setup", () => ({ Setup: () => null }));
vi.mock("./ConversationPage", () => ({ ConversationPage: () => null }));
vi.mock("./SignalBand", () => ({ SignalBand: () => null }));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
  document.getElementById("root")?.remove();
  window.history.replaceState(null, "", "/runs");
});

it("starts expanded and folds without unmounting the page or losing navigation", () => {
  window.history.replaceState(null, "", "/runs?layout=list");
  render(<PlatformApp />);
  const page = screen.getByRole("heading", { name: "Ejecuciones de prueba" });
  const toggle = screen.getByRole("button", { name: "Plegar menú lateral" });
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(toggle);
  expect(
    screen
      .getByRole("button", { name: "Expandir menú lateral" })
      .getAttribute("aria-expanded"),
  ).toBe("false");
  expect(
    document.querySelector(".platform-sidebar")?.getAttribute("data-collapsed"),
  ).toBe("true");
  const nav = screen.getByRole("navigation", { name: "Navegación principal" });
  expect(nav.id).toBe(toggle.getAttribute("aria-controls"));
  for (const [name, href] of [
    ["Repositorios", "/repositories"],
    ["Ejecuciones", "/runs"],
    ["Documentación", "/docs"],
    ["Configuración", "/setup"],
  ]) {
    const link = within(nav).getByRole("link", { name });
    expect(link.getAttribute("href")).toBe(href);
    expect(link.getAttribute("title")).toBe(name);
  }
  expect(
    within(nav)
      .getByRole("link", { name: "Ejecuciones" })
      .getAttribute("aria-current"),
  ).toBe("page");
  expect(screen.getByRole("heading", { name: "Ejecuciones de prueba" })).toBe(
    page,
  );
  expect(window.location.search).toBe("?layout=list");
  expect(localStorage.getItem("frog-sidebar-collapsed")).toBe("true");
  fireEvent.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  expect(localStorage.getItem("frog-sidebar-collapsed")).toBe("false");
});

it("restores the folded preference on another page", () => {
  localStorage.setItem("frog-sidebar-collapsed", "true");
  window.history.replaceState(null, "", "/docs");
  render(<PlatformApp />);
  expect(
    screen.getByRole("button", { name: "Expandir menú lateral" }),
  ).toBeTruthy();
  expect(
    screen
      .getByRole("link", { name: "Documentación" })
      .getAttribute("aria-current"),
  ).toBe("page");
});

it.each(["false", "invalid"])("treats preference %s as expanded", (value) => {
  localStorage.setItem("frog-sidebar-collapsed", value);
  render(<PlatformApp />);
  expect(
    screen.getByRole("button", { name: "Plegar menú lateral" }),
  ).toBeTruthy();
});

it("still folds and expands when browser storage rejects reads and writes", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new DOMException("Storage blocked", "SecurityError");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("Storage blocked", "SecurityError");
  });
  render(<PlatformApp />);
  fireEvent.click(screen.getByRole("button", { name: "Plegar menú lateral" }));
  fireEvent.click(
    screen.getByRole("button", { name: "Expandir menú lateral" }),
  );
  expect(
    screen.getByRole("button", { name: "Plegar menú lateral" }),
  ).toBeTruthy();
});

it("keeps unavailable configuration out of the folded menu", () => {
  const root = document.createElement("div");
  root.id = "root";
  root.setAttribute("data-setup-available", "false");
  document.body.append(root);
  render(<PlatformApp />);
  fireEvent.click(screen.getByRole("button", { name: "Plegar menú lateral" }));
  expect(screen.queryByRole("link", { name: "Configuración" })).toBeNull();
});
