import { createRequire } from "node:module";
import { afterEach, beforeEach, expect, test } from "vitest";
import { installFilmPresentation } from "./demos/film-presentation.js";

// Reuse the frontend's DOM test environment; the recording package stays Node-only.
const { JSDOM } = createRequire(new URL("../frontend/package.json", import.meta.url))("jsdom");
let dom: any;
let win: Window & typeof globalThis;
beforeEach(() => {
  dom = new JSDOM('<button id="gap">Open requirement</button>', { runScripts: "outside-only", pretendToBeVisual: true });
  win = dom.window;
  Object.defineProperty(win.Element.prototype, "getBoundingClientRect", { value: () => ({ x: 40, y: 60, left: 40, top: 60, right: 240, bottom: 100, width: 200, height: 40 }) });
  // Same serialization boundary as page.evaluate, including its closures.
  win.eval(`(${installFilmPresentation.toString()})("Traces: find missing code and tests")`);
});
afterEach(() => dom.window.close());

/** @implements REQ-284 @implements REQ-285 */
test("cursor is painted before any action and remains visible at the viewport edge", () => {
  const cursor = win.document.querySelector('[data-testid="film-cursor"]') as HTMLElement;
  expect(cursor.querySelector("svg path")).not.toBeNull();
  expect(cursor.style.display).not.toBe("none");
  win.document.dispatchEvent(new win.MouseEvent("pointermove", { clientX: 9999, clientY: 9999 }));
  expect(Number.parseInt(cursor.style.left) + 30).toBe(win.innerWidth);
  expect(Number.parseInt(cursor.style.top) + 38).toBe(win.innerHeight);
});

test("click highlights the actual target while the named caption stays readable", () => {
  win.__releaseFilm.caption("Open REQ-284 <wording>");
  win.document.querySelector("button")!.dispatchEvent(new win.MouseEvent("pointerdown", { bubbles: true }));
  const highlight = win.document.querySelector('[data-testid="film-highlight"]') as HTMLElement;
  expect(highlight.style.display).toBe("block");
  expect(highlight.style.left).toBe("36px");
  expect(highlight.style.width).toBe("208px");
  expect(win.document.querySelector('[data-testid="film-caption"]')!.textContent).toBe("Open REQ-284 <wording>");
  expect(win.document.querySelector("wording")).toBeNull();
  win.document.querySelector("button")!.remove();
  expect(highlight.style.display).toBe("block");
});

test("remembers even an error that disappeared between caption frames", () => {
  const error = win.document.createElement("p");
  error.setAttribute("role", "alert");
  error.textContent = "list_all_elements timed out";
  win.document.body.append(error);
  win.__releaseFilm.check(0);
  error.remove();
  win.__releaseFilm.check(500);
  expect([...win.__releaseFilm.problems]).toContain("Visible error or alarm: list_all_elements timed out");
});

test("a tree label highlights its clickable row, not the whole sidebar", () => {
  const sidebar = win.document.createElement("div");
  sidebar.dataset.testid = "sidebar";
  sidebar.innerHTML = '<div class="element-item"><span class="element-title">REQ-003</span></div>';
  win.document.body.append(sidebar);
  const row = sidebar.querySelector(".element-item")!;
  Object.defineProperty(row, "getBoundingClientRect", { value: () => ({ left: 50, top: 80, right: 350, bottom: 120, width: 300, height: 40 }) });
  row.querySelector("span")!.dispatchEvent(new win.MouseEvent("pointerdown", { bubbles: true }));
  const highlight = win.document.querySelector('[data-testid="film-highlight"]') as HTMLElement;
  expect(highlight.style.left).toBe("46px");
  expect(highlight.style.width).toBe("308px");
});

test("rejects continuous loading over one second, including replaced nodes", () => {
  const spinner = win.document.createElement("div");
  spinner.className = "loading-state";
  win.document.body.append(spinner);
  win.__releaseFilm.check(0);
  spinner.replaceWith(spinner.cloneNode());
  win.__releaseFilm.check(1000);
  expect(win.__releaseFilm.problems.size).toBe(0);
  win.__releaseFilm.check(1001);
  expect([...win.__releaseFilm.problems]).toContain("Loading exceeded one second");
});

test("short loading states and ordinary status counters are allowed", () => {
  const status = win.document.createElement("div");
  status.setAttribute("role", "status");
  status.textContent = "42 elements";
  win.document.body.append(status);
  const spinner = win.document.createElement("div");
  spinner.setAttribute("aria-busy", "true");
  win.document.body.append(spinner);
  win.__releaseFilm.check(0);
  spinner.remove();
  win.__releaseFilm.check(500);
  win.__releaseFilm.check(5000);
  expect(win.__releaseFilm.problems.size).toBe(0);
});

test("rejects the pipeline alarm reported in the owner review", () => {
  const alarm = win.document.createElement("button");
  alarm.dataset.testid = "pipeline-indicator";
  alarm.dataset.state = "stopped";
  alarm.textContent = "Pipeline stopped";
  win.document.body.append(alarm);
  win.__releaseFilm.check(0);
  expect([...win.__releaseFilm.problems]).toContain("Visible error or alarm: Pipeline stopped");
});

/** @implements REQ-284 @implements REQ-285 */
test("a click highlight is removed when its step ends", () => {
  win.document.querySelector("button")!.dispatchEvent(new win.MouseEvent("pointerdown", { bubbles: true }));
  const highlight = win.document.querySelector('[data-testid="film-highlight"]') as HTMLElement;
  expect(highlight.style.display).toBe("block");
  win.__releaseFilm.unmark();
  expect(highlight.style.display).toBe("none");
});

test("determinate progressbars do not trigger loading exceeded, while indeterminate ones still do", () => {
  const determinate = win.document.createElement("span");
  determinate.setAttribute("role", "progressbar");
  determinate.setAttribute("aria-valuenow", "1");
  win.document.body.append(determinate);
  win.__releaseFilm.check(0);
  win.__releaseFilm.check(2000);
  expect(win.__releaseFilm.problems.size).toBe(0);

  determinate.remove();
  const indeterminate = win.document.createElement("span");
  indeterminate.setAttribute("role", "progressbar");
  win.document.body.append(indeterminate);
  win.__releaseFilm.check(2100);
  win.__releaseFilm.check(3200);
  expect([...win.__releaseFilm.problems]).toContain("Loading exceeded one second");
});
