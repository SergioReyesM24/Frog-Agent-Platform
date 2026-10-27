// @vitest-environment jsdom
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SignalBand } from "./SignalBand";

let reducedMotion = false;
let finePointer = true;
const media = new Map<string, MediaQueryList>();
const originalAnimate = Element.prototype.animate;
beforeEach(() => {
  reducedMotion = false; finePointer = true; media.clear();
  Element.prototype.animate = vi.fn(() => ({ cancel: vi.fn() }) as unknown as Animation);
  vi.spyOn(performance, "now").mockReturnValue(100);
  vi.stubGlobal("matchMedia", (query: string) => {
    const result = new EventTarget();
    Object.defineProperty(result, "matches", { get: () => query.includes("reduced-motion") ? reducedMotion : finePointer });
    media.set(query, result as MediaQueryList);
    return result;
  });
});
afterEach(() => {
  cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks();
  Element.prototype.animate = originalAnimate;
});
function prepare() {
  const view = render(<><SignalBand /><main className="platform-content"><section /><button>Action</button></main></>);
  const band = view.container.querySelector<HTMLDivElement>(".platform-signal-band")!;
  vi.spyOn(band, "getBoundingClientRect").mockReturnValue({ left: 232, top: 400, width: 1000, height: 196 } as DOMRect);
  const patterns = [...band.querySelectorAll("svg")];
  patterns.forEach(pattern => vi.spyOn(pattern, "getBoundingClientRect").mockReturnValue({ left: 232 } as DOMRect));
  const content = view.container.querySelector("section")!;
  function move(x = 500, y = 470, target: Element = content) {
    fireEvent(target, new MouseEvent("pointermove", { bubbles: true, clientX: x, clientY: y }));
  }
  return { ...view, band, patterns, move };
}
describe("SignalBand interaction", () => {
  it("activates only the hovered row and segment through transparent containers", () => {
    const { band, patterns, move } = prepare();
    expect(band.getAttribute("aria-hidden")).toBe("true");
    move(500, 390);
    expect(band.querySelectorAll('[data-state="active"]')).toHaveLength(0);
    move();
    expect(band.querySelectorAll('[data-state="active"]')).toHaveLength(1);
    expect(patterns[1].querySelector('[data-state="active"]')).toBeNull();
    expect(patterns[3].querySelector('[data-state="active"]')).toBeNull();
    expect(patterns[2].querySelector('rect[x="268"]')?.getAttribute("width")).toBe("32");
  });
  it("preserves previous segments and their opening when crossing a row quickly", () => {
    const { patterns, move } = prepare();
    move();
    const first = patterns[2].querySelector<SVGRectElement>('rect[x="268"]')!;
    const animate = vi.mocked(Element.prototype.animate);
    const opening = animate.mock.results[animate.mock.contexts.indexOf(first)].value as Animation;
    move(650, 470);
    expect(first.isConnected).toBe(true);
    expect(first.getAttribute("x")).toBe("268");
    expect(first.dataset.state).toBe("closing");
    expect(opening.cancel).not.toHaveBeenCalled();
    expect(patterns[2].querySelector('[data-state="active"]')).not.toBeNull();
  });
  it("finishes opening, holds, wipes left to right, and removes completed segments", () => {
    const { band, move } = prepare();
    move();
    const animate = vi.mocked(Element.prototype.animate);
    expect(animate.mock.calls[0][1]).toMatchObject({ duration: 550, fill: "forwards" });
    const count = animate.mock.calls.length;
    move(500, 200);
    expect(animate.mock.calls[count]).toEqual([
      [{ clipPath: "inset(0 0 0 0) fill-box" }, { clipPath: "inset(0 0 0 100%) fill-box" }],
      expect.objectContaining({ delay: 1200, duration: 1300, fill: "both" }),
    ]);
    const closing = animate.mock.results[count].value as Animation;
    const fill = animate.mock.contexts[count] as Element;
    (closing.onfinish as () => void)();
    expect(fill.isConnected).toBe(false);
    expect(band.querySelectorAll('[data-state="active"]')).toHaveLength(0);
  });
  it("cancels exits on re-entry without restarting or duplicating the opening", () => {
    const { band, move } = prepare();
    move();
    const animate = vi.mocked(Element.prototype.animate);
    const count = animate.mock.calls.length;
    move(500, 200);
    const exits = animate.mock.results.slice(count).map(result => result.value as Animation);
    move();
    exits.forEach(exit => expect(exit.cancel).toHaveBeenCalled());
    expect(animate.mock.calls.length).toBe(count * 2);
    expect(band.querySelectorAll('[data-state="active"]')).toHaveLength(count);
  });
  it("preserves row spacing and directions and aligns fills across moving tile boundaries", () => {
    const { patterns, move } = prepare();
    expect(patterns.map(pattern => pattern.style.animationDirection)).toEqual([
      "normal", "reverse", "normal", "reverse", "normal", "reverse", "normal",
    ]);
    expect(new Set(patterns.map(pattern => pattern.querySelector("pattern")!.getAttribute("width"))).size).toBe(7);
    vi.mocked(patterns[1].getBoundingClientRect).mockReturnValue({ left: -500 } as DOMRect);
    move(500, 442);
    expect(patterns[1].querySelector('rect[x="996"]')?.getAttribute("width")).toBe("48");
    move(234, 494);
    expect(patterns[3].querySelector('rect[x="-16"]')?.getAttribute("width")).toBe("28");
  });
  it("disables motion for accessibility and cancels all resources on unmount", () => {
    const { band, move, unmount } = prepare();
    move();
    reducedMotion = true;
    media.get("(prefers-reduced-motion: reduce)")!.dispatchEvent(new Event("change"));
    expect(band.querySelectorAll(".platform-signal-fill")).toHaveLength(0);
    move();
    expect(band.querySelectorAll(".platform-signal-fill")).toHaveLength(0);
    reducedMotion = false; finePointer = false;
    move();
    expect(band.querySelectorAll(".platform-signal-fill")).toHaveLength(0);
    finePointer = true;
    move();
    const animations = vi.mocked(Element.prototype.animate).mock.results.map(result => result.value as Animation);
    unmount();
    animations.forEach(animation => expect(animation.cancel).toHaveBeenCalled());
  });
});
