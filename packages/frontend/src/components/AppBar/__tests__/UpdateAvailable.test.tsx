// @vitest-environment jsdom
// @implements WID-027
// @implements WID-162
// @implements WID-162.show_update_button
// @implements COM-2851
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { registerHeaderAction } from "@/shell/registry";
import { HeaderActions } from "../UpdateAvailable";

const report = vi.fn();
function ReportBug() {
  return <button data-spec-id="WID-027" onClick={report}>Report bug</button>;
}
function OtherAction() {
  return <button>Other action</button>;
}
registerHeaderAction(ReportBug, { slot: "report-bug" });

let root: Root;
let host: HTMLDivElement;
const sessionWindow = window as unknown as { __SPEC_EDITOR_UPDATE_SESSION__?: string };

afterEach(async () => {
  if (root) await act(async () => root.unmount());
  host?.remove();
  delete sessionWindow.__SPEC_EDITOR_UPDATE_SESSION__;
  window.sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it.each(["no session", "pending", "no newer release", "request fails"])(
  "keeps Report bug in place and clickable with %s",
  async (scenario) => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    if (scenario !== "no session") sessionWindow.__SPEC_EDITOR_UPDATE_SESSION__ = "test-session";
    const fetchStatus = vi.fn(() => {
      if (scenario === "pending") return new Promise<Response>(() => {});
      if (scenario === "request fails") return Promise.reject(new TypeError("offline"));
      return Promise.resolve(new Response(JSON.stringify({ state: "idle", installed: "2.0", newer: null })));
    });
    vi.stubGlobal("fetch", fetchStatus);
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => root.render(<HeaderActions actions={[OtherAction, ReportBug, OtherAction]} />));

    const buttons = Array.from(host.querySelectorAll("button"));
    expect(buttons.map((button) => button.textContent)).toEqual(["Other action", "Report bug", "Other action"]);
    expect(host.querySelector('[data-testid="update-available-button"]')).toBeNull();
    expect(buttons[1].disabled).toBe(false);
    await act(async () => buttons[1].click());
    expect(report).toHaveBeenCalledTimes(1);
    expect(fetchStatus).toHaveBeenCalledTimes(scenario === "no session" ? 0 : 1);
  },
);

it.each([true, false])("shows the traced update action and confirmation with report action: %s", async (withReport) => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  sessionWindow.__SPEC_EDITOR_UPDATE_SESSION__ = "test-session";
  const fetchStatus = vi.fn(async () => new Response(JSON.stringify({
    state: "idle", installed: "2.0", newer: "2.0.1",
    notes_url: "https://example.com/releases/2.0.1", running_work: ["Running task"],
  })));
  vi.stubGlobal("fetch", fetchStatus);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => root.render(<HeaderActions actions={withReport ? [ReportBug, OtherAction] : [OtherAction]} />));
  const buttons = Array.from(host.querySelectorAll("button"));
  expect(buttons.map((button) => button.textContent)).toEqual(["Update available", "Other action"]);
  expect(buttons[0].getAttribute("data-spec-id")).toBe("WID-162");
  await act(async () => buttons[0].click());
  const dialog = document.querySelector('[role="dialog"]')!;
  expect(dialog.closest('[data-spec-id="WID-162"]')).not.toBeNull();
  expect(dialog.querySelector('[data-testid="update-installed"]')?.textContent).toBe("2.0");
  expect(dialog.querySelector('[data-testid="update-newer"]')?.textContent).toBe("2.0.1");
  expect(dialog.querySelector("a")?.getAttribute("href")).toBe("https://example.com/releases/2.0.1");
  expect(dialog.textContent).toContain("The server restarts");
  expect(dialog.textContent).toContain("Running task");
  expect(dialog.textContent).toContain("The update waits for it");
  expect(fetchStatus).toHaveBeenCalledTimes(1);
  await act(async () => (dialog.querySelector('[aria-label="Close"]') as HTMLButtonElement).click());
  expect(document.querySelector('[role="dialog"]')).toBeNull();
  expect(fetchStatus).toHaveBeenCalledTimes(1);
});
