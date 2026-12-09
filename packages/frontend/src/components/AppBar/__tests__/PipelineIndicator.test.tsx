// @vitest-environment jsdom
/** @implements REQ-190 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PipelineIndicator } from "../PipelineIndicator";
import { lifecycleLine } from "../pipelineData";

const { usePipelineState } = vi.hoisted(() => ({ usePipelineState: vi.fn() }));
vi.mock("../pipelineData", async (importOriginal) => ({ ...await importOriginal<typeof import("../pipelineData")>(), usePipelineState }));
vi.mock("@/shell/pluginLoader", async (importOriginal) => ({ ...await importOriginal<typeof import("@/shell/pluginLoader")>(), useHasPlugins: () => true }));
vi.mock("@/shell/registry", () => ({ findView: () => ({ view: { timeAxis: "design", mediaAxis: "dynamic" } }) }));
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: Root;
let container: HTMLDivElement;
afterEach(() => { act(() => root.unmount()); container.remove(); });

describe("pipeline reason disclosure", () => {
  it("labels a healthy running engine as running", async () => {
    usePipelineState.mockReturnValue({ state: "normal", reason: "The engine is running.", restart: null, lastAnswerAt: null, restartingTo: null });
    container = document.createElement("div");
    document.body.append(container);
    await act(async () => { root = createRoot(container); root.render(<PipelineIndicator />); });
    expect(container.querySelector("button")?.textContent).toBe("Pipeline running");
  });

  /** @implements COM-2621 */
  it("shows starting with the warm-up step and its elapsed time, then running without a step", async () => {
    const ok = (lifecycle: Record<string, unknown>) => ({ state: "ok" as const, data: { lifecycle } });
    const starting = lifecycleLine(ok({ state: "starting", step: "restore_projections", step_elapsed_s: 12 }));
    expect(starting).toBe("starting — restore_projections (12 s)");
    usePipelineState.mockReturnValue({ state: "normal", reason: "The engine is running.", restart: null, lastAnswerAt: null, restartingTo: null, lifecycle: starting });
    container = document.createElement("div");
    document.body.append(container);
    await act(async () => { root = createRoot(container); root.render(<PipelineIndicator />); });
    const chip = container.querySelector("button")!;
    expect(chip.textContent).toContain("starting — restore_projections (12 s)");
    expect(chip.dataset.lifecycle).toBe("starting — restore_projections (12 s)");

    const running = lifecycleLine(ok({ state: "running", step: null, step_elapsed_s: null }));
    expect(running).toBe("running");
    usePipelineState.mockReturnValue({ state: "normal", reason: "The engine is running.", restart: null, lastAnswerAt: null, restartingTo: null, lifecycle: running });
    await act(async () => { root.render(<PipelineIndicator />); });
    expect(chip.dataset.lifecycle).toBe("running");
    expect(chip.textContent).toBe("Pipeline running");
    expect(chip.textContent).not.toContain("restore_projections");
  });

  /** @implements REQ-393 */
  it("polled lifecycle elapsed from step start", () => {
    const startedAt = Date.now() / 1000 - 7;
    const line = lifecycleLine({ state: "ok", data: { lifecycle: { state: "starting", step: "build_indexes", step_started_at: startedAt } } });
    expect(line).toMatch(/^starting — build_indexes \((7|8) s\)$/);
  });

  for (const state of ["stopped", "paused", "attention", "nodata"]) {
    it(`explains ${state} in place and provides a separate navigation link`, async () => {
      usePipelineState.mockReturnValue({ state, reason: "Paused by operator for inspection.", restart: "previous restart diagnostic", lastAnswerAt: null, restartingTo: null });
      container = document.createElement("div");
      document.body.append(container);
      const before = window.location.href;
      await act(async () => { root = createRoot(container); root.render(<PipelineIndicator />); });
      const chip = container.querySelector("button")!;
      expect(chip.title).toContain("Paused by operator");
      expect(chip.title).toContain("previous restart diagnostic");
      act(() => chip.click());
      expect(document.querySelector('[data-testid="pipeline-reason"]')?.textContent).toContain("Paused by operator");
      expect(window.location.href).toBe(before);
      expect(document.querySelector('[data-testid="pipeline-reason"] a')?.getAttribute("href")).toBe("?time=design&media=dynamic&view=timeline");
      act(() => document.querySelector('[data-testid="pipeline-reason"] a')!.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true })));
      expect(document.querySelector('[data-testid="pipeline-reason"]')).not.toBeNull();
      act(() => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })));
      expect(document.querySelector('[data-testid="pipeline-reason"]')).toBeNull();
      expect(document.activeElement).toBe(chip);
    });
  }
});
