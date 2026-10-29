// @vitest-environment jsdom
import { useState } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SearchField, SearchSelect } from "./SearchControls";

it("keeps searchable options inside a dialog's interactive layer", () => {
  render(<dialog open aria-label="Crear"><SearchSelect label="Repositorio modal" value="api" options={[{value: "api", label: "API"}]} onChange={vi.fn()} /></dialog>);
  fireEvent.focus(screen.getByRole("combobox", {name: "Repositorio modal"}));
  const option = screen.getByRole("option", {name: "API"});
  expect(option.closest("dialog")).toBe(screen.getByRole("dialog", {name: "Crear"}));
});

afterEach(cleanup);
const options = [
  { value: "api", label: "API de producción", description: "Plataforma · main" },
  { value: "web", label: "Frontend", description: "Equipo web · develop" },
];
function Picker({ onChange = vi.fn() }: { onChange?: (value: string) => void }) {
  const [value, setValue] = useState("api");
  return <SearchSelect label="Repositorio" value={value} options={options} onChange={next => { setValue(next); onChange(next); }} />;
}
describe("Search controls", () => {
  it("opens from the search bar or arrow, but not the label or surrounding field", () => {
    render(<Picker />);
    const input = screen.getByRole("combobox", {name: "Repositorio"});
    fireEvent.click(screen.getByText("Repositorio", {selector: "label"}));
    fireEvent.click(input.closest(".search-select")!);
    expect(input.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("listbox")).toBeNull();

    fireEvent.click(input);
    expect(screen.getByRole("listbox")).toBeTruthy();
    fireEvent.keyDown(input, {key: "Escape"});
    fireEvent.click(screen.getByRole("button", {name: "Mostrar opciones de Repositorio"}));
    expect(screen.getByRole("listbox")).toBeTruthy();
  });

  it("filters by name, ID and description without changing the selection until confirmed", () => {
    const changed = vi.fn();
    render(<Picker onChange={changed} />);
    const input = screen.getByRole("combobox");
    fireEvent.focus(input);
    fireEvent.change(input, {target: {value: "develop"}});
    expect(screen.getAllByRole("option")).toHaveLength(1);
    expect(changed).not.toHaveBeenCalled();
    fireEvent.keyDown(input, {key: "Escape"});
    expect((input as HTMLInputElement).value).toBe("API de producción");
    fireEvent.click(input);
    fireEvent.change(input, {target: {value: "produccion"}});
    expect(screen.getByRole("option").textContent).toContain("producción");
    fireEvent.change(input, {target: {value: "web"}});
    fireEvent.keyDown(input, {key: "ArrowDown"});
    fireEvent.keyDown(input, {key: "Enter"});
    expect(changed).toHaveBeenCalledWith("web");
    expect((input as HTMLInputElement).value).toBe("Frontend");
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("bounds results while searching the entire catalog and reports empty results", () => {
    render(<SearchSelect label="Repositorio" value="" options={Array.from({length: 500}, (_, index) => ({ value: String(index), label: `Service ${index}` }))} onChange={vi.fn()} />);
    const input = screen.getByRole("combobox");
    fireEvent.focus(input);
    expect(screen.getAllByRole("option")).toHaveLength(60);
    fireEvent.change(input, {target: {value: "Service 499"}});
    expect(screen.getAllByRole("option")).toHaveLength(1);
    fireEvent.change(input, {target: {value: "missing"}});
    expect(screen.getByText(/No hay coincidencias/)).toBeTruthy();
    fireEvent.pointerDown(document.body);
    expect(input.getAttribute("aria-expanded")).toBe("false");
  });

  it("keeps manual tracker keys available while selecting names commits their IDs", () => {
    const changed = vi.fn();
    render(<SearchSelect label="Proyecto Jira" value="OLD" options={[{value: "APP", label: "Aplicación"}]} onChange={changed} onInputValue={changed} />);
    const input = screen.getByRole("combobox");
    fireEvent.focus(input);
    fireEvent.change(input, {target: {value: "CUSTOM"}});
    expect(changed).toHaveBeenLastCalledWith("CUSTOM");
    expect(screen.getByText(/introducir la clave/)).toBeTruthy();
    fireEvent.change(input, {target: {value: "aplicacion"}});
    fireEvent.click(screen.getByRole("option"));
    expect(changed).toHaveBeenLastCalledWith("APP");
  });

  it("provides a clear button for shared searches", () => {
    const changed = vi.fn();
    render(<SearchField aria-label="Buscar repositorios" value="web" onChange={changed} />);
    fireEvent.click(screen.getByRole("button", {name: "Limpiar Buscar repositorios"}));
    expect(changed).toHaveBeenCalledWith("");
  });
});

it("only consumes Escape while its popup is open so the dialog can close afterwards", () => {
  render(<SearchSelect label="Workflow modal" value="change" options={[{value: "change", label: "Change"}]} onChange={vi.fn()} />);
  const input = screen.getByRole("combobox");
  expect(fireEvent.keyDown(input, {key: "Escape"})).toBe(true);
  fireEvent.focus(input);
  expect(fireEvent.keyDown(input, {key: "Escape"})).toBe(false);
  expect(fireEvent.keyDown(input, {key: "Escape"})).toBe(true);
});
