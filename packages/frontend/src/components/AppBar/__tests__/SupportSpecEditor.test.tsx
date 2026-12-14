// @vitest-environment jsdom
// @implements WID-163
// @implements WID-163.render_support_control
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pluginsState } from "@/shell/pluginLoader";
import { registerHeaderAction } from "@/shell/registry";
import { SUPPORT_STORAGE_KEY, SupportSpecEditor, render_support_control } from "../SupportSpecEditor";
import { HeaderActions } from "../UpdateAvailable";

function ReportBug() {
  return <button data-spec-id="WID-027">Report bug</button>;
}
function OtherAction() {
  return <button>Other action</button>;
}
registerHeaderAction(ReportBug, { slot: "report-bug" });

type TestWindow = {
  __SPEC_EDITOR_UPDATE_SESSION__?: string;
  __SPEC_EDITOR_SUPPORT_API__?: string;
  __SPEC_EDITOR_SUPPORT_STATE__?: unknown;
};

let root: Root;
let host: HTMLDivElement;
const originalPluginsStatus = pluginsState.status;
const testWindow = window as unknown as TestWindow;

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  pluginsState.status = "ready";
  window.localStorage.clear();
  window.sessionStorage.clear();
  delete testWindow.__SPEC_EDITOR_UPDATE_SESSION__;
  delete testWindow.__SPEC_EDITOR_SUPPORT_API__;
  delete testWindow.__SPEC_EDITOR_SUPPORT_STATE__;
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  if (root) await act(async () => root.unmount());
  host?.remove();
  pluginsState.status = originalPluginsStatus;
  window.localStorage.clear();
  window.sessionStorage.clear();
  delete testWindow.__SPEC_EDITOR_UPDATE_SESSION__;
  delete testWindow.__SPEC_EDITOR_SUPPORT_API__;
  delete testWindow.__SPEC_EDITOR_SUPPORT_STATE__;
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("WID-163 Support spec-editor header control", () => {
  it("renders off by default in the free-version WID-027 slot and yields to WID-162 when newer", async () => {
    testWindow.__SPEC_EDITOR_UPDATE_SESSION__ = "test-session";
    let newer: string | null = null;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ state: "idle", installed: "2.0", newer })),
      ),
    );

    await act(async () => root.render(<HeaderActions actions={[OtherAction]} />));

    const buttons = Array.from(host.querySelectorAll("button"));
    expect(buttons.map((b) => b.getAttribute("data-testid") ?? b.textContent)).toEqual([
      "support-spec-editor-button",
      "Other action",
    ]);
    const widget = host.querySelector('[data-spec-id="WID-163"]')!;
    expect(widget).not.toBeNull();
    expect(widget.getAttribute("data-state")).toBe("off");
    expect(host.querySelector('[data-testid="support-control-state"]')?.textContent).toBe("Off");
    expect(host.querySelector('[data-testid="support-bonus-progress"]')?.getAttribute("aria-valuenow")).toBe("0");

    // Commercial plugin present: WID-027 holds the slot instead of Support spec-editor.
    await act(async () => root.render(<HeaderActions actions={[ReportBug, OtherAction]} />));
    expect(host.querySelector('[data-testid="support-spec-editor-button"]')).toBeNull();
    expect(Array.from(host.querySelectorAll("button")).map((b) => b.textContent)).toEqual([
      "Report bug",
      "Other action",
    ]);

    // Free version with a newer release: WID-162 takes that same slot.
    newer = "2.0.1";
    await act(async () => root.unmount());
    root = createRoot(host);
    await act(async () => root.render(<HeaderActions actions={[OtherAction]} />));
    expect(host.querySelector('[data-testid="support-spec-editor-button"]')).toBeNull();
    expect(host.querySelector('[data-testid="update-available-button"]')?.textContent).toBe("Update available");
  });

  it("toggles contribution mode, validates and saves limits, and shows activity and bonus progress", async () => {
    testWindow.__SPEC_EDITOR_SUPPORT_API__ = "/api/support";
    const posts: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "POST") {
          const body = JSON.parse(String(init.body));
          posts.push(body);
          return new Response(
            JSON.stringify({
              ...body,
              activity: { runs: 5, tokens: 245000, windowShareUsedPercent: 14 },
              bonus: { acceptedWindowSharePercent: 14, targetWindowSharePercent: 20, freeMonthsEarned: 1 },
            }),
          );
        }
        return new Response(
          JSON.stringify({
            enabled: false,
            limits: {
              cpuSharePercent: 25,
              diskSpaceGb: 10,
              windowSharePercent: 10,
              allowedHours: "22:00-07:00",
              account: "",
            },
            activity: { runs: 5, tokens: 245000, windowShareUsedPercent: 14 },
            bonus: { acceptedWindowSharePercent: 14, targetWindowSharePercent: 20, freeMonthsEarned: 1 },
          }),
        );
      }),
    );

    await act(async () => root.render(render_support_control()));

    expect(host.querySelector('[data-testid="support-bonus-percent"]')?.textContent).toBe("70%");
    const trigger = host.querySelector('[data-testid="support-spec-editor-button"]') as HTMLButtonElement;
    await act(async () => trigger.click());

    const dialog = document.querySelector('[role="dialog"]')!;
    expect(dialog).not.toBeNull();
    expect(dialog.querySelector('[data-testid="support-activity-runs"]')?.textContent).toBe("5");
    expect(dialog.querySelector('[data-testid="support-activity-tokens"]')?.textContent).toBe("245,000");
    expect(dialog.querySelector('[data-testid="support-activity-window"]')?.textContent).toBe("14%");
    expect(dialog.querySelector('[data-testid="support-dialog-bonus-bar"]')?.getAttribute("aria-valuenow")).toBe("70");

    // Invalid CPU share shows inline error and does not save.
    await act(async () => {
      setInputValue(dialog.querySelector('[data-testid="support-limit-cpu"]') as HTMLInputElement, "150");
    });
    await act(async () => {
      (dialog.querySelector('[data-testid="support-form"]') as HTMLFormElement).requestSubmit();
    });
    expect(dialog.querySelector('[data-testid="support-validation-error"]')?.textContent).toContain("1 and 100%");
    expect(posts).toHaveLength(0);

    // Toggle on and save valid CPU, disk, usage window, hours and account limits.
    await act(async () => {
      (dialog.querySelector('[data-testid="support-mode-toggle"]') as HTMLInputElement).click();
      setInputValue(dialog.querySelector('[data-testid="support-limit-cpu"]') as HTMLInputElement, "40");
      setInputValue(dialog.querySelector('[data-testid="support-limit-disk"]') as HTMLInputElement, "30");
      setInputValue(dialog.querySelector('[data-testid="support-limit-window"]') as HTMLInputElement, "15");
      setInputValue(dialog.querySelector('[data-testid="support-limit-hours"]') as HTMLInputElement, "23:00-06:00");
      setInputValue(dialog.querySelector('[data-testid="support-limit-account"]') as HTMLInputElement, "claude-team");
    });
    await act(async () => {
      (dialog.querySelector('[data-testid="support-form"]') as HTMLFormElement).requestSubmit();
    });

    expect(posts).toEqual([
      {
        enabled: true,
        limits: {
          cpuSharePercent: 40,
          diskSpaceGb: 30,
          windowSharePercent: 15,
          allowedHours: "23:00-06:00",
          account: "claude-team",
        },
      },
    ]);
    expect(dialog.querySelector('[data-testid="support-saved-notice"]')?.textContent).toBe("Limits saved.");
    expect(dialog.querySelector('[data-testid="support-saved-limits"]')?.textContent).toContain(
      "On · CPU 40% · Disk 30 GB · Window 15% · Hours 23:00-06:00 · Account claude-team",
    );
    expect(host.querySelector('[data-testid="support-control-state"]')?.textContent).toBe("On");

    const stored = JSON.parse(window.localStorage.getItem(SUPPORT_STORAGE_KEY) || "{}");
    expect(stored.enabled).toBe(true);
    expect(stored.limits.account).toBe("claude-team");

    await act(async () => {
      (dialog.querySelector('[data-testid="support-close"]') as HTMLButtonElement).click();
    });
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("omits the free-month header progress bar and notes optional participation when paid", async () => {
    await act(async () => root.render(<SupportSpecEditor paid />));
    expect(host.querySelector('[data-testid="support-bonus-progress"]')).toBeNull();
    await act(async () => {
      (host.querySelector('[data-testid="support-spec-editor-button"]') as HTMLButtonElement).click();
    });
    expect(document.querySelector('[data-testid="support-paid-optional"]')?.textContent).toContain(
      "optional for paying customers",
    );
  });
});
