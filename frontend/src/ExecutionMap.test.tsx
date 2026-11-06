// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ExecutionMap } from "./ExecutionMap";

afterEach(cleanup);
const run = {
  execution_id: "attempt-1",
  repository: "service",
  title: "Review a PR",
  status: "SUCCESS",
};

it("expands the selected repository and links to its exact execution", () => {
  render(
    <ExecutionMap
      runs={[run]}
      repositories={["service", "other"]}
      href={(item) => `/runs?execution_id=${item.execution_id}`}
    />,
  );
  expect(screen.queryByRole("link", { name: /Review a PR/ })).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: "service 1 ejecuciones" }),
  );
  expect(
    screen.getByRole("link", { name: /Review a PR/ }).getAttribute("href"),
  ).toBe("/runs?execution_id=attempt-1");
  expect(
    screen
      .getByRole("button", { name: "service 1 ejecuciones" })
      .getAttribute("aria-expanded"),
  ).toBe("true");
  expect(
    [...document.querySelectorAll("path")].every((path) =>
      path.getAttribute("d")?.includes(" Q "),
    ),
  ).toBe(true);
});

it("retains camera and expansion through polling and detail navigation", () => {
  const page = render(
    <ExecutionMap
      runs={[run]}
      repositories={["service"]}
      href={() => "/runs?execution_id=attempt-1"}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Ampliar mapa" }));
  const camera =
    document.querySelector<HTMLElement>(".graph-scene")!.style.transform;
  fireEvent.click(
    screen.getByRole("button", { name: "service 1 ejecuciones" }),
  );
  const link = screen.getByRole("link", { name: /Review a PR/ });
  fireEvent.click(link);
  page.rerender(
    <ExecutionMap
      runs={[{ ...run }]}
      repositories={["service"]}
      href={() => "/runs?execution_id=attempt-1"}
    />,
  );
  expect(
    document.querySelector<HTMLElement>(".graph-scene")!.style.transform,
  ).toBe(camera);
  expect(screen.getByRole("link", { name: /Review a PR/ })).toBe(link);
  expect(link.style.getPropertyValue("--graph-enter-x")).not.toBe("");
});

it("offers camera controls and help with an empty map", () => {
  render(<ExecutionMap runs={[]} repositories={[]} href={() => undefined} />);
  expect(screen.getByText("Frog")).toBeTruthy();
  expect(screen.getByText(/Arrastra para moverte/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Reducir mapa" }));
  fireEvent.click(screen.getByRole("button", { name: "Centrar mapa" }));
  expect(
    document.querySelector<HTMLElement>(".graph-scene")!.style.transform,
  ).toBe("translate(0px, 0px) scale(0.75)");
});
