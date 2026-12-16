// @vitest-environment jsdom
/**
 * The element card's sections: per-section skeleton and error, plugin
 * sections inside the named sections, the markdown Description and its
 * clamp, Delivery without a plan.
 *
 * @implements CON-092
 * @implements CON-093
 * @implements CON-096
 * @implements CON-209
 * @implements CON-214
 * @implements COM-3047
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ElementDetail } from "@/components/ElementDetail";
import { MarkdownText } from "@/components/MarkdownText";
import { ATLAS_HOST_THEME_TOKENS } from "@/shell/atlasEmbedding";
import { registerDetailSection } from "@/shell/registry";
import { Description, ElementDesignText, deliveryState } from "../ElementDesignText";

// The shared-read cache (REQ-099) is keyed by the client object, so each test gets a fresh one.
const { callToolJson, client } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, client: { current: { callToolJson } } };
});
vi.mock("@/shell/pluginLoader", async (importOriginal) => ({ ...await importOriginal<typeof import("@/shell/pluginLoader")>(), useHasPlugins: () => true }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => client.current }));
vi.mock("@/mcp/useControlVisibility", () => ({ useControlVisibility: () => false }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SECTIONS = ["description", "attributes", "acceptance", "delivery", "relationships", "provenance"];

const CARD = {
  available: true,
  title: "Local stand",
  status: "reviewed",
  aspect: "implementation",
  element_type: "host",
  parent: "ENV-1",
  children: ["HOST-2", "HOST-3"],
  titles: { "ENV-1": "Environment", "SRC-1": "Owner review", "REQ-1": "Requirement" },
  derived_from: ["SRC-1"],
  content: "The stand the owner runs.",
  attributes: { mcp_port: 3081 },
  attribute_fields: [
    { name: "mcp_port", label: "MCP port of the stand", type: "number" },
    { name: "base_url", label: "Base URL", type: "string" },
  ],
  acceptance: [
    { id: "AC-1", kind: "deterministic", expected: "Run exits 0" },
    { id: "AC-2", kind: "judge", expected: "The card shows every row" },
  ],
  relationships: { implements: [{ target: "REQ-1", suspect: true }] },
  changes: [{ ts: "2026-10-12T10:00:00Z", agent: "analyst" }],
  own: { plan: { plan_id: "PLAN-1", status: "in_progress" }, tasks: [], verify: [], deploy: null, open_questions: 0 },
};

let container: HTMLDivElement;
let root: Root | undefined;

const section = (name: string) => container.querySelector(`[data-card-section="${name}"]`)!;
const count = (name: string) => Number(section(name).querySelector(".element-design-text-count")?.textContent);

async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<ElementDesignText elementId="HOST-1" />);
  });
}

beforeEach(() => {
  callToolJson.mockReset();
  client.current = { callToolJson };
  window.localStorage.clear();
  container = document.createElement("div");
  document.body.appendChild(container);
});
afterEach(() => {
  // The static-markup tests mount no root.
  act(() => root?.unmount());
  root = undefined;
  container.remove();
  vi.useRealTimers();
});

describe("element card section loading error and plugin sections", () => {
  /** @implements CON-205 */
  it("acceptance row wraps at 280: preserves the expectation, kind icon and result in the inspector", async () => {
    const expected = "The criterion expectation remains readable in a narrow inspector and wraps into complete lines";
    callToolJson.mockImplementation(async (tool: string) => tool === "load_card" ? {
      ...CARD,
      acceptance: [{ id: "AC-1", kind: "deterministic", expected }],
      own: { ...CARD.own, verify: [{ criterion: "AC-1", result: "passed", ts: "2026-10-12T10:00:00Z", run_id: "tester-1" }] },
    } : { bindings: [] });
    container.style.width = "280px";
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDesignText elementId="HOST-1" placement="inspector" />);
    });
    const row = container.querySelector<HTMLElement>('[data-spec-id="CON-205"]')!;
    expect(row.querySelector('[data-testid="design-ac-id"]')?.textContent).toBe("AC-1");
    expect(row.querySelector('[data-testid="design-ac-expected"]')?.textContent).toBe(expected);
    expect(row.querySelector('[data-testid="design-ac-kind"]')?.getAttribute("aria-label")).toBe("deterministic");
    expect(row.querySelector('svg[data-icon="deterministic"]')).not.toBeNull();
    expect(row.querySelector('[data-testid="design-ac-result"]')?.textContent).toBe("pass");
    expect(row.querySelector('[data-testid="design-ac-result"]')?.getAttribute("href")).toContain("tester-1");
    expect(row.querySelector('[data-testid="design-ac-result-time"]')?.getAttribute("datetime")).toBe("2026-10-12T10:00:00Z");
  });

  it("opens a code binding in its own repository outside the model directory", async () => {
    callToolJson.mockImplementation((tool: string) => Promise.resolve(tool === "code_bindings" ? {
      bindings: [{ element_id: "HOST-1", path: "src/stand.py", abs_path: "/checkout/code/src/stand.py", line: 42, language: "python" }],
    } : tool === "read_file" ? { content: "# @implements HOST-1\ndef stand(): pass", start_line: 22 } : CARD));
    await mount();
    const location = container.querySelector<HTMLAnchorElement>('[data-testid="code-location"]')!;
    expect(location.textContent).toBe("src/stand.py:42");
    await act(async () => location.click());
    expect(callToolJson).toHaveBeenCalledWith("read_file", {
      code_dir: "/checkout/code", file_path: "src/stand.py", start_line: 22, end_line: 82,
    });
    expect(container.querySelector('[data-testid="code-viewer"]')?.textContent).toContain("@implements HOST-1");
  });

  it("shows a skeleton per section, no error of its own in a failed section, counts of entries and plugin sections inside Acceptance", async () => {
    registerDetailSection({
      id: "test-verdicts",
      section: "acceptance",
      component: ({ elementId }) => <div data-testid="plugin-verdicts">verdicts of {elementId}</div>,
    });
    let answer: (card: unknown) => void = () => {};
    callToolJson.mockImplementation((tool: string) =>
      tool === "load_card"
        ? new Promise((resolve) => (answer = resolve))
        : tool === "code_bindings"
          ? Promise.reject(new Error("code index offline"))
          : Promise.resolve({}),
    );
    await mount();

    // While the card loads, each section shows its own skeleton.
    expect([...container.querySelectorAll("[data-card-section]")].map((s) => s.getAttribute("data-card-section"))).toEqual(SECTIONS);
    for (const name of SECTIONS) {
      expect(section(name).querySelector('[data-testid="design-section-skeleton"]'), name).not.toBeNull();
    }

    await act(async () => answer(CARD));

    // CON-152: the failed Code read shows no error of its own (it retries by itself); the others render.
    expect(container.querySelectorAll('[data-testid="design-section-error"]')).toHaveLength(0);
    expect(container.querySelectorAll('[data-testid="design-section-retry"]')).toHaveLength(0);
    expect(container.querySelector('[data-testid="design-code"]')!.querySelector('[data-testid="design-section-skeleton"]')).not.toBeNull();
    expect(container.querySelectorAll('[data-testid="design-section-skeleton"]')).toHaveLength(1);
    expect(section("description").textContent).toContain("The stand the owner runs.");

    // A count badge equals the entries of its section.
    expect(count("attributes")).toBe(section("attributes").querySelectorAll("tbody tr").length);
    expect(count("attributes")).toBe(1);
    expect(count("acceptance")).toBe(section("acceptance").querySelectorAll('[data-testid="design-ac-row"]').length);
    expect(count("relationships")).toBe(section("relationships").querySelectorAll('[data-testid="design-link-chip"]').length);
    expect(count("relationships")).toBe(5);

    // The plugin section is inside Acceptance; nothing follows the last section.
    const plugin = container.querySelector('[data-testid="plugin-verdicts"]')!;
    expect(plugin.textContent).toBe("verdicts of HOST-1");
    expect(plugin.closest("[data-card-section]")!.getAttribute("data-card-section")).toBe("acceptance");
    const body = container.querySelector(".element-design-text-body")!;
    expect(body.lastElementChild!.getAttribute("data-card-section")).toBe("provenance");
  });

  it("shows a failed card read as one message for the screen, not in each section", async () => {
    callToolJson.mockImplementation((tool: string) =>
      tool === "load_card" ? Promise.reject(new Error("model unreachable")) : Promise.resolve({ bindings: [] }),
    );
    await mount();
    const messages = container.querySelectorAll('[data-testid="screen-read-message"]');
    expect(messages).toHaveLength(1);
    expect(messages[0].textContent).toContain("load_card(HOST-1): model unreachable");
    expect(container.querySelectorAll('[data-testid="design-section-error"]')).toHaveLength(0);
    expect(container.querySelectorAll('[data-testid="design-section-retry"]')).toHaveLength(0);
    expect(container.querySelector('[data-testid="design-header-id"]')!.textContent).toBe("HOST-1");
    expect(container.querySelector(".error-banner")).toBeNull();
  });

  // @implements REQ-099#AC-7
  it("reuses a pending Code read across a remount without aborting the load request", async () => {
    let answer!: (data: unknown) => void;
    callToolJson.mockImplementation((tool: string) => tool === "code_bindings"
      ? new Promise((resolve) => { answer = resolve; })
      : Promise.resolve(CARD));
    await mount();
    const signal = callToolJson.mock.calls.find(([tool]) => tool === "code_bindings")![2].signal as AbortSignal;
    act(() => root!.unmount());
    expect(signal.aborted).toBe(false);
    await mount();
    await act(async () => answer({ bindings: [{ element_id: "HOST-1", path: "src/card.py", line: 42 }] }));
    expect(container.querySelector('[data-testid="code-row"]')?.textContent).toContain("src/card.py:42");
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "code_bindings")).toHaveLength(1);
  });

  it.each(["error", "json-error", "timeout"])("isolates a Code source %s and retries by itself without reloading the aggregate", async (outcome) => {
    vi.useFakeTimers();
    let late!: (data: unknown) => void;
    let reads = 0;
    callToolJson.mockImplementation((tool: string) => {
      if (tool === "load_card") return Promise.resolve(CARD);
      if (tool !== "code_bindings") return Promise.resolve({});
      if (++reads === 1) {
        if (outcome === "error") return Promise.reject(new Error("code index offline"));
        if (outcome === "json-error") return Promise.resolve({ error: "code index offline" });
        return new Promise((resolve) => { late = resolve; });
      }
      return Promise.resolve({ bindings: [{ element_id: "HOST-1", path: "src/card.py", line: 42 }] });
    });
    await mount();
    expect(section("description").textContent).toContain("The stand the owner runs.");
    const code = container.querySelector('[data-testid="design-code"]')!;
    const initialSignal = callToolJson.mock.calls.find(([tool]) => tool === "code_bindings")![2].signal as AbortSignal;
    if (outcome === "timeout") {
      expect(code.querySelector('[data-testid="design-section-skeleton"]')).not.toBeNull();
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(initialSignal.aborted).toBe(true);
    }
    expect(container.querySelectorAll('[data-testid="design-section-error"]')).toHaveLength(0);
    expect(code.querySelector('[data-testid="design-section-retry"]')).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    if (outcome === "timeout") {
      await act(async () => { late({ bindings: [{ element_id: "HOST-1", path: "obsolete.py", line: 1 }] }); });
    }
    expect(code.querySelector('[data-testid="code-row"]')?.textContent).toContain("src/card.py:42");
    expect(code.textContent).not.toContain("obsolete.py");
    expect(code.querySelector('[data-testid="design-section-error"]')).toBeNull();
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "load_card")).toHaveLength(1);
    expect(reads).toBe(2);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("element card attributes hide empty", () => {
  it("lists only attributes with a value, labelled by short name with the declared title as tooltip, and marks a suspect link", async () => {
    callToolJson.mockImplementation(async (tool: string) => (tool === "load_card" ? CARD : { bindings: [] }));
    await mount();
    const rows = [...section("attributes").querySelectorAll("tbody tr")].map((r) => [r.querySelector("th")!.textContent, r.querySelector("th")!.getAttribute("title"), r.querySelector("td")!.textContent]);
    expect(rows).toEqual([["mcp_port", "MCP port of the stand", "3081"]]);
    const groups = [...section("relationships").querySelectorAll('[data-testid="design-link-group"]')].map((g) => g.getAttribute("data-role"));
    expect(groups.slice(0, 2)).toEqual(["parent", "children"]);
    expect(section("relationships").querySelector('[data-role="parent"] [data-testid="design-link-chip"]')!.textContent).toBe("ENV-1 · Environment");
    expect(section("relationships").querySelectorAll('[data-role="implements"] [data-testid="design-link-suspect"]')).toHaveLength(1);
    expect(section("relationships").querySelectorAll('[data-role="parent"] [data-testid="design-link-suspect"]')).toHaveLength(0);
  });
});

describe("element card markdown renderer", () => {
  const TEXT = ["# Scope", "", "The card calls `render_card` once.", "", "- keeps the order", "- never dumps JSON", "", "| Field | Type |", "| --- | --- |", "| port | number |"].join("\n");

  it("renders a heading, a list, a code span and a table as elements, with no literal markdown", () => {
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<MarkdownText text={TEXT} />);
    expect(host.querySelector("h4")!.textContent).toBe("Scope");
    expect([...host.querySelectorAll("ul li")].map((li) => li.textContent)).toEqual(["keeps the order", "never dumps JSON"]);
    expect(host.querySelector("code")!.textContent).toBe("render_card");
    expect([...host.querySelectorAll("table th")].map((c) => c.textContent)).toEqual(["Field", "Type"]);
    expect([...host.querySelectorAll("table td")].map((c) => c.textContent)).toEqual(["port", "number"]);
    expect(host.textContent).not.toMatch(/[#`|]|---|(^|\s)- /);
  });

  it("renders AS-IS and TO-BE blocks as two labelled panels", () => {
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<MarkdownText text={"Intro.\n\n**AS-IS.** Raw text.\n\n**TO-BE.** Rendered text."} />);
    const panels = [...host.querySelectorAll(".markdown-text-panel")];
    expect(panels.map((p) => p.querySelector("h5")!.textContent)).toEqual(["AS-IS", "TO-BE"]);
    expect(panels.map((p) => p.querySelector("p")!.textContent)).toEqual(["Raw text.", "Rendered text."]);
    expect(host.textContent).not.toContain("*");
  });

  it("shows a three-line content whole with no Show more control, and the control for a longer one", async () => {
    const own = (root = createRoot(container));
    await act(async () => own.render(<Description text={"one\ntwo\nthree"} />));
    expect(container.querySelector('[data-testid="design-text-more"]')).toBeNull();
    expect(container.querySelector(".is-clamped")).toBeNull();
    expect(container.textContent).toBe("one two three");

    const long = Array.from({ length: 20 }, (_, i) => `Paragraph ${i + 1}.`).join("\n\n");
    await act(async () => own.render(<Description text={long} />));
    const more = container.querySelector('[data-testid="design-text-more"]') as HTMLElement;
    expect(more.textContent).toBe("Show more");
    expect(container.querySelector(".is-clamped")).not.toBeNull();
    await act(async () => more.click());
    expect(container.querySelector(".is-clamped")).toBeNull();
    expect(container.textContent).toContain("Paragraph 20.");
  });
});

describe("element card delivery without plan", () => {
  it("renders no plan chip, no task strip and no lone dash; a never-run criterion has no time or run link; the Inbox link shows the count", async () => {
    const card = {
      ...CARD,
      acceptance: [{ id: "AC-1", kind: "judge", expected: "Never verified yet" }],
      own: { plan: null, tasks: [], verify: [], deploy: null, open_questions: 2 },
    };
    callToolJson.mockImplementation(async (tool: string) => (tool === "load_card" ? card : { bindings: [] }));
    await mount();

    const delivery = section("delivery");
    expect(delivery.querySelector('[data-testid="design-plan-chip"]')).toBeNull();
    expect(delivery.querySelector('[data-testid="design-task-strip"]')).toBeNull();
    expect(delivery.querySelector('[data-testid="design-deploy-host"]')).toBeNull();
    const texts = [...delivery.querySelectorAll("p, span, li, a")].map((e) => e.textContent!.trim());
    expect(texts.filter((t) => /^[—-]?$/.test(t))).toEqual([]);
    expect(container.querySelector('[data-testid="design-header-delivery"]')!.textContent).toBe("draft");

    const badge = section("acceptance").querySelector('[data-testid="design-ac-result"]')!;
    expect(badge.textContent).toBe("never run");
    expect(badge.tagName).toBe("SPAN");
    expect(badge.getAttribute("href")).toBeNull();
    expect(section("acceptance").querySelector('[data-testid="design-ac-result-time"]')).toBeNull();

    const inbox = delivery.querySelectorAll('[data-testid="design-inbox-link"]');
    expect(inbox).toHaveLength(1);
    expect(inbox[0].textContent).toBe("2 open questions → Inbox");
    expect(inbox[0].getAttribute("href")).toBe("?view=inbox&inboxQuery=HOST-1");
    // The questions themselves are in the Inbox, not on the card.
    expect(delivery.querySelectorAll("li")).toHaveLength(0);
  });
});

describe("element card live signals and per-state coverage", () => {
  /** @implements CON-214 */
  it("live signal observed and overdue waiting", async () => {
    const observedCard = {
      ...CARD,
      status: "tested",
      live_evidence: {
        verdict: "confirmed",
        observed: true,
        waiting: false,
        overdue: false,
        expected_at: null,
        signal: {
          kind: "operation",
          name: "sync",
          operation: "COM-9991.sync",
          operations: ["COM-9991.sync"],
          host: "HOST-prod",
        },
        last_observation: {
          ts: "2026-12-06T01:00:00Z",
          revision: "rev-42",
          run_id: "run-live-3",
          event_seq: 19,
          operation: "COM-9991.sync",
          outcome: "ok",
          host: "HOST-prod",
        },
        state_coverage: [
          {
            operation: "COM-9991.sync",
            name: "sync",
            states: {
              ok: { observed: true, first_seen: "2026-12-06T01:00:00Z", trace_id: "run-live-3" },
              empty: { observed: false, first_seen: null, trace_id: null },
              refused: { observed: false, first_seen: null, trace_id: null },
            },
          },
        ],
      },
    };
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "load_card") return observedCard;
      if (tool === "code_bindings") return { bindings: [] };
      return { element_type: "component" };
    });

    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDetail elementId="COM-9991" placement="main" />);
    });

    const livePanel = container.querySelector<HTMLElement>('[data-spec-id="CON-214"][data-testid="design-live-signals"]')!;
    expect(livePanel).not.toBeNull();
    expect(livePanel.closest('[data-spec-id="WID-079"]')).not.toBeNull();
    expect(livePanel.closest('[data-spec-id="WID-115"]')).not.toBeNull();
    expect(livePanel.querySelector('[data-testid="design-live-signal-kind"]')?.textContent).toBe("operation");
    expect(livePanel.querySelector('[data-testid="design-live-signal-name"]')?.textContent).toBe("sync");
    expect(livePanel.querySelector('[data-testid="design-live-signal-operation"]')?.textContent).toBe("COM-9991.sync");
    expect(livePanel.querySelector('[data-testid="design-live-signal-host"]')?.textContent).toBe("HOST-prod");
    expect(livePanel.querySelector('[data-testid="design-live-signal-observed"]')?.textContent).toBe("observed");
    expect(livePanel.querySelector('[data-testid="design-live-waiting"]')).toBeNull();

    const lastObs = livePanel.querySelector<HTMLElement>('[data-testid="design-live-last-observation"]')!;
    expect(lastObs).not.toBeNull();
    expect(lastObs.querySelector('[data-testid="design-live-last-time"]')?.getAttribute("datetime")).toBe("2026-12-06T01:00:00Z");
    expect(lastObs.querySelector('[data-testid="design-live-last-revision"]')?.textContent).toBe("revision rev-42");
    const runLink = lastObs.querySelector<HTMLAnchorElement>('[data-testid="design-live-last-link"]')!;
    expect(runLink.textContent).toBe("run");
    expect(runLink.getAttribute("href")).toBe("?view=runs&element=run-live-3");

    // COM-515: live evidence comes from load_card without a separate live-evidence fetch.
    const calledTools = callToolJson.mock.calls.map(([tool]) => tool);
    expect(calledTools.filter((t) => t === "load_card")).toHaveLength(1);
    expect(calledTools).not.toContain("element_view");
    expect(calledTools).not.toContain("journal_query");

    // Event link fallback when run_id is absent and event_seq is present.
    act(() => root?.unmount());
    callToolJson.mockReset();
    client.current = { callToolJson };
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "load_card"
        ? {
            ...observedCard,
            live_evidence: {
              ...observedCard.live_evidence,
              last_observation: { ...observedCard.live_evidence.last_observation, run_id: null, event_seq: 19 },
            },
          }
        : { bindings: [] },
    );
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDesignText elementId="COM-9991" />);
    });
    const eventLink = container.querySelector<HTMLAnchorElement>('[data-testid="design-live-last-link"]')!;
    expect(eventLink.textContent).toBe("event #19");
    expect(eventLink.getAttribute("href")).toBe("?view=run-log&element=COM-9991&seq=19");
    expect(callToolJson.mock.calls.map(([tool]) => tool).every((t) => t === "load_card" || t === "code_bindings")).toBe(true);

    // Overdue tested element waiting for its live signal without a post-release observation.
    act(() => root?.unmount());
    client.current = { callToolJson };
    const overdueCard = {
      ...CARD,
      status: "tested",
      live_evidence: {
        verdict: "waiting",
        observed: false,
        waiting: true,
        overdue: true,
        expected_at: "2026-12-06T00:30:00Z",
        signal: {
          kind: "operation",
          name: "sync",
          operation: "COM-9992.sync",
          operations: ["COM-9992.sync"],
          host: "HOST-prod",
        },
        last_observation: null,
        state_coverage: [
          {
            operation: "COM-9992.sync",
            name: "sync",
            states: {
              ok: { observed: false, first_seen: null, trace_id: null },
              empty: { observed: false, first_seen: null, trace_id: null },
              refused: { observed: false, first_seen: null, trace_id: null },
            },
          },
        ],
      },
    };
    callToolJson.mockImplementation(async (tool: string) => (tool === "load_card" ? overdueCard : { bindings: [] }));
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDesignText elementId="COM-9992" />);
    });

    const overduePanel = container.querySelector<HTMLElement>('[data-spec-id="CON-214"][data-testid="design-live-signals"]')!;
    expect(overduePanel.querySelector('[data-testid="design-live-signal-observed"]')?.textContent).toBe("not observed");
    expect(overduePanel.querySelector('[data-testid="design-live-last-observation"]')).toBeNull();
    const waitingRow = overduePanel.querySelector<HTMLElement>('[data-testid="design-live-waiting"]')!;
    expect(waitingRow).not.toBeNull();
    expect(waitingRow.querySelector('[data-testid="design-live-waiting-state"]')?.textContent).toBe("waiting");
    expect(waitingRow.querySelector('[data-testid="design-live-overdue"]')?.textContent).toBe("overdue");
    expect(waitingRow.querySelector('[data-testid="design-live-expected-time"]')?.getAttribute("datetime")).toBe("2026-12-06T00:30:00Z");
    expect(waitingRow.querySelector('[data-testid="design-live-expected"]')?.textContent).toContain("Expected by");
  });

  /** @implements CON-214 */
  it("live coverage per state two operations", async () => {
    const twoOpCard = {
      ...CARD,
      status: "confirmed",
      live_evidence: {
        verdict: "confirmed",
        observed: true,
        waiting: false,
        overdue: false,
        expected_at: null,
        signal: {
          kind: "operation",
          name: "first",
          operation: "COM-9991.first",
          operations: ["COM-9991.first", "COM-9991.second"],
          host: "HOST-prod",
        },
        last_observation: {
          ts: "2026-12-06T01:10:00Z",
          revision: "rev-42",
          run_id: "run-live-3",
          event_seq: 21,
          operation: "COM-9991.second",
          outcome: "ok",
          host: "HOST-prod",
        },
        state_coverage: [
          {
            operation: "COM-9991.first",
            name: "first",
            states: {
              ok: { observed: true, first_seen: "2026-12-06T00:10:00Z", trace_id: "run-live-1" },
              empty: { observed: true, first_seen: "2026-12-06T00:15:00Z", trace_id: "run-live-2" },
              refused: { observed: false, first_seen: null, trace_id: null },
            },
          },
          {
            operation: "COM-9991.second",
            name: "second",
            states: {
              ok: { observed: true, first_seen: "2026-12-06T01:10:00Z", trace_id: "run-live-3" },
              empty: { observed: false, first_seen: null, trace_id: null },
              refused: { observed: false, first_seen: null, trace_id: null },
            },
          },
        ],
      },
    };
    callToolJson.mockImplementation(async (tool: string) => (tool === "load_card" ? twoOpCard : { bindings: [] }));
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDesignText elementId="COM-9991" />);
    });

    const coverage = container.querySelector<HTMLElement>('[data-testid="design-live-coverage"]')!;
    expect(coverage).not.toBeNull();
    expect(coverage.querySelector("h5")?.textContent).toBe("Live coverage per state");
    const ops = [...coverage.querySelectorAll<HTMLElement>('[data-testid="design-live-coverage-op"]')];
    expect(ops).toHaveLength(2);
    expect(ops.map((op) => op.getAttribute("data-operation"))).toEqual(["COM-9991.first", "COM-9991.second"]);

    const statesOf = (opEl: HTMLElement) =>
      (["ok", "empty", "refused"] as const).map((s) => opEl.querySelector(`[data-testid="design-live-state-${s}"]`)?.textContent);
    expect(statesOf(ops[0])).toEqual(["ok: observed", "empty: observed", "refused: not observed"]);
    expect(statesOf(ops[1])).toEqual(["ok: observed", "empty: not observed", "refused: not observed"]);
    expect(ops[0].querySelector('[data-testid="design-live-state-refused"]')?.getAttribute("data-observed")).toBe("false");
    expect(ops[1].querySelector('[data-testid="design-live-state-empty"]')?.getAttribute("data-observed")).toBe("false");

    // Empty-section rule (CON-093): an element with empty live_evidence collapses to one catalog line.
    act(() => root?.unmount());
    client.current = { callToolJson };
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "load_card" ? { ...CARD, live_evidence: { verdict: "unobservable", signal: null, state_coverage: [] } } : { bindings: [] },
    );
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDesignText elementId="COM-9993" />);
    });
    const emptyLive = container.querySelector<HTMLElement>('[data-testid="design-live-signals"]')!;
    expect(emptyLive.classList.contains("is-empty")).toBe(true);
    expect(emptyLive.querySelector('[data-testid="design-empty"]')?.textContent).toBe("No live signals");
    expect(emptyLive.querySelector(".element-design-text-count")).toBeNull();
  });
});

describe("CON-209 tested element status icon and colour", () => {
  const globalsCss = readFileSync(join(__dirname, "../../../styles/globals.css"), "utf8");
  const discussCss = readFileSync(join(__dirname, "../../../components/ElementDiscussChat.module.css"), "utf8");

  function cssDecl(css: string, selectorPattern: RegExp, prop: string): string {
    const match = css.match(new RegExp(`${selectorPattern.source}[^\\{]*\\{[^}]*${prop}\\s*:\\s*([^;]+);`));
    return match?.[1]?.trim() ?? "";
  }

  function resolveRootToken(tokenExpr: string): string {
    const m = tokenExpr.match(/^var\((--[a-z-]+)\)$/);
    if (!m) return tokenExpr;
    const rootBlock = globalsCss.match(/:root\s*\{([^}]+)\}/)?.[1] ?? "";
    const def = rootBlock.match(new RegExp(`${m[1]}\\s*:\\s*([^;]+);`));
    return def?.[1]?.trim() ?? "";
  }

  async function renderCardWithStatus(status: string) {
    act(() => root?.unmount());
    callToolJson.mockReset();
    client.current = { callToolJson };
    const card = { ...CARD, status, own: { plan: null, tasks: [], verify: [], deploy: null, open_questions: 0 } };
    callToolJson.mockImplementation(async (tool: string) => (tool === "load_card" ? card : { bindings: [] }));
    await mount();
    const chip = container.querySelector<HTMLElement>('[data-testid="design-header-status"]')!;
    const icon = chip.querySelector<SVGSVGElement>("svg.element-design-text-icon")!;
    return {
      chip,
      icon,
      iconName: icon.getAttribute("data-icon"),
      iconPath: icon.querySelector("path")?.getAttribute("d") ?? "",
      delivery: container.querySelector('[data-testid="design-header-delivery"]')?.textContent ?? "",
    };
  }

  /** @implements CON-209 */
  it("renders tested status with its own icon and colour, distinct from draft and confirmed, without adding a delivery state", async () => {
    const tested = await renderCardWithStatus("tested");
    expect(tested.chip.getAttribute("data-status")).toBe("tested");
    expect(tested.chip.getAttribute("data-spec-id")).toBe("CON-209");
    expect(tested.chip.textContent?.trim()).toBe("tested");
    expect(tested.chip.matches('.element-design-text-status[data-status="tested"]')).toBe(true);
    expect(tested.icon.matches('.element-design-text-status[data-status="tested"] .element-design-text-icon')).toBe(true);
    expect(tested.iconName).toBe("tested");
    expect(tested.iconPath).toBeTruthy();
    expect(tested.delivery).toBe("draft");

    const draft = await renderCardWithStatus("draft");
    const confirmed = await renderCardWithStatus("confirmed");

    // Distinct icon glyph and icon identifier from draft and from confirmed.
    expect(tested.iconName).not.toBe(draft.iconName);
    expect(tested.iconName).not.toBe(confirmed.iconName);
    expect(tested.iconPath).not.toBe(draft.iconPath);
    expect(tested.iconPath).not.toBe(confirmed.iconPath);

    // Distinct border and icon colours in the element card status rule (globals.css).
    const cardBorder = (s: string) =>
      cssDecl(globalsCss, new RegExp(`\\.element-design-text-status\\[data-status="${s}"\\](?!\\s+\\.element-design-text-icon)`), "border-color");
    const cardIconColor = (s: string) =>
      cssDecl(globalsCss, new RegExp(`\\.element-design-text-status\\[data-status="${s}"\\]\\s+\\.element-design-text-icon`), "color");

    expect(cardBorder("tested")).toBe("var(--accent)");
    expect(cardIconColor("tested")).toBe("var(--accent)");
    expect(cardBorder("tested")).not.toBe(cardBorder("draft"));
    expect(cardBorder("tested")).not.toBe(cardBorder("confirmed"));
    expect(cardIconColor("tested")).not.toBe(cardIconColor("draft"));
    expect(cardIconColor("tested")).not.toBe(cardIconColor("confirmed"));

    const testedHex = resolveRootToken(cardIconColor("tested"));
    const draftHex = resolveRootToken(cardIconColor("draft"));
    const confirmedHex = resolveRootToken(cardIconColor("confirmed"));
    expect(testedHex).toMatch(/^#[0-9a-f]{3,6}$/i);
    expect(testedHex).not.toBe(draftHex);
    expect(testedHex).not.toBe(confirmedHex);

    // Tested is an element status only and adds no delivery state.
    const deliveryStates = [
      deliveryState(undefined),
      deliveryState({ plan: null, tasks: [], verify: [], deploy: null }),
      deliveryState({ plan: { plan_id: "P1", status: "in_progress" }, tasks: [], verify: [], deploy: null }),
      deliveryState({ plan: { plan_id: "P1", status: "in_progress" }, tasks: [{ task_id: "T1", status: "running" }], verify: [], deploy: null }),
      deliveryState({ plan: { plan_id: "P1", status: "in_progress" }, tasks: [{ task_id: "T1", status: "done" }], verify: [], deploy: null }),
      deliveryState({ plan: { plan_id: "P1", status: "done" }, tasks: [], verify: [], deploy: { state: "released" } }),
    ];
    expect(deliveryStates).not.toContain("tested");
  });

  /** @implements CON-209 */
  it("defines a distinct tested colour in lineage, discuss chat and atlas status variables", () => {
    const lineageBg = (s: string) =>
      cssDecl(globalsCss, new RegExp(`\\.lineage-status\\[data-status="${s}"\\]`), "background");
    expect(lineageBg("tested")).toBe("var(--accent)");
    expect(lineageBg("tested")).not.toBe(lineageBg("draft"));
    expect(lineageBg("tested")).not.toBe(lineageBg("confirmed"));

    const chatBorder = (s: string) =>
      cssDecl(discussCss, new RegExp(`\\.elementChip\\[data-status=${s}\\]`), "border-color");
    expect(chatBorder("tested")).toBe("var(--accent)");
    expect(chatBorder("tested")).not.toBe(chatBorder("draft"));
    expect(chatBorder("tested")).not.toBe(chatBorder("confirmed"));

    expect(ATLAS_HOST_THEME_TOKENS["--se-atlas-status-tested"]).toBe("var(--accent)");
    expect(ATLAS_HOST_THEME_TOKENS["--se-atlas-status-tested"]).not.toBe(ATLAS_HOST_THEME_TOKENS["--se-atlas-status-draft"]);
    expect(ATLAS_HOST_THEME_TOKENS["--se-atlas-status-tested"]).not.toBe(ATLAS_HOST_THEME_TOKENS["--se-atlas-status-confirmed"]);
  });
});

describe("milestone readiness card", () => {
  /** @implements COM-3040 */
  it("renders readiness table (status, where now, blocker, next step) and N of M ready summary for a milestone element", async () => {
    const milestoneCard = {
      ...CARD,
      title: "Release 2.0",
      status: "reviewed",
      aspect: "sources",
      element_type: "milestone",
      attributes: { kind: "release", target: "2026-12-31" },
      relationships: { includes: [{ target: "REQ-DONE" }, { target: "REQ-5" }] },
      milestone_readiness: {
        ready: 1,
        total: 2,
        summary: "1 of 2 ready",
        main_blocker: { element: "REQ-5", title: "Blocked item", reason: "open question Q-9" },
        rows: [
          {
            element: "REQ-DONE",
            title: "Confirmed item",
            status: "confirmed",
            ready: true,
            where_now: { state: "confirmed" },
            blocker: null,
            next_step: null,
          },
          {
            element: "REQ-5",
            title: "Blocked item",
            status: "draft",
            ready: false,
            where_now: { state: "question", question_id: "Q-9" },
            blocker: "open question Q-9",
            next_step: "answer_question",
          },
        ],
      },
    };
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "load_card" ? milestoneCard : { bindings: [] },
    );

    const navigated: string[] = [];
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDesignText elementId="M-2.0" onNavigate={(id) => navigated.push(id)} />);
    });

    const card = container.querySelector<HTMLElement>('[data-testid="milestone-readiness-card"]')!;
    expect(card).not.toBeNull();
    expect(card.querySelector('[data-testid="milestone-readiness-summary"]')?.textContent).toBe("1 of 2 ready");

    const rows = Array.from(card.querySelectorAll<HTMLElement>('[data-testid="milestone-readiness-row"]'));
    expect(rows).toHaveLength(2);

    expect(rows[0].getAttribute("data-element-id")).toBe("REQ-DONE");
    expect(rows[0].querySelector('[data-testid="milestone-readiness-status"]')?.textContent).toBe("confirmed");
    expect(rows[0].querySelector('[data-testid="milestone-readiness-where"]')?.textContent).toBe("confirmed");
    expect(rows[0].querySelector('[data-testid="milestone-readiness-blocker"]')?.textContent).toBe("—");
    expect(rows[0].querySelector('[data-testid="milestone-readiness-next"]')?.textContent).toBe("—");

    expect(rows[1].getAttribute("data-element-id")).toBe("REQ-5");
    expect(rows[1].querySelector('[data-testid="milestone-readiness-status"]')?.textContent).toBe("draft");
    expect(rows[1].querySelector('[data-testid="milestone-readiness-where"]')?.textContent).toBe("question");
    expect(rows[1].querySelector('[data-testid="milestone-readiness-blocker"]')?.textContent).toBe("open question Q-9");
    expect(rows[1].querySelector('[data-testid="milestone-readiness-next"]')?.textContent).toBe("answer_question");

    // Clicking an included element chip navigates to it.
    await act(async () => {
      rows[1].querySelector<HTMLButtonElement>('[data-testid="milestone-readiness-chip"]')?.click();
    });
    expect(navigated).toEqual(["REQ-5"]);
  });
});

describe("confirmed source open elements marker", () => {
  /** @implements COM-3047 */
  it("renders a deduplicated marker once per (element, source) pair on an open element card and navigates to the source", async () => {
    const cardWithMarkers = {
      ...CARD,
      status: "tested",
      titles: { ...CARD.titles, "SRC-1": "Owner review", "SRC-2": "Follow-up" },
      confirmed_source_open_markers: [
        {
          marker: "confirmed_source_open_elements",
          element_id: "HOST-1",
          source_id: "SRC-1",
          element_status: "tested",
        },
        // Duplicate pair must be deduplicated so only one marker renders per (element, source).
        {
          marker: "confirmed_source_open_elements",
          element_id: "HOST-1",
          source_id: "SRC-1",
          element_status: "tested",
        },
        {
          marker: "confirmed_source_open_elements",
          element_id: "HOST-1",
          source_id: "SRC-2",
          element_status: "tested",
        },
      ],
    };
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "load_card" ? cardWithMarkers : { bindings: [] },
    );

    const navigated: string[] = [];
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDesignText elementId="HOST-1" onNavigate={(id) => navigated.push(id)} />);
    });

    const box = container.querySelector<HTMLElement>('[data-testid="confirmed-source-open-markers"]')!;
    expect(box).not.toBeNull();

    const markers = Array.from(box.querySelectorAll<HTMLElement>('[data-testid="confirmed-source-open-marker"]'));
    expect(markers).toHaveLength(2);
    expect(markers.map((m) => [m.getAttribute("data-element-id"), m.getAttribute("data-source-id")])).toEqual([
      ["HOST-1", "SRC-1"],
      ["HOST-1", "SRC-2"],
    ]);
    expect(markers[0].querySelector('[data-testid="confirmed-source-open-marker-status"]')?.textContent).toBe("(tested)");
    expect(markers[0].textContent).toContain("SRC-1");

    await act(async () => {
      markers[0].querySelector<HTMLButtonElement>('[data-testid="confirmed-source-open-marker-target"]')?.click();
    });
    expect(navigated).toEqual(["SRC-1"]);
    // Rendering the marker never calls any write tool to file a new source.
    expect(callToolJson.mock.calls.map(([tool]) => tool)).not.toContain("write_element");
  });

  /** @implements COM-3047 */
  it("renders deduplicated markers on a confirmed source card pointing to open elements and hides when empty", async () => {
    const sourceCard = {
      ...CARD,
      title: "Confirmed Source",
      status: "confirmed",
      aspect: "sources",
      element_type: "source",
      titles: { "HOST-1": "Open Host" },
      confirmed_source_open_markers: [
        {
          marker: "confirmed_source_open_elements",
          element_id: "HOST-1",
          source_id: "SRC-1",
          element_status: "reviewed",
        },
        {
          marker: "confirmed_source_open_elements",
          element_id: "HOST-1",
          source_id: "SRC-1",
          element_status: "reviewed",
        },
      ],
    };
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "load_card" ? sourceCard : { bindings: [] },
    );

    const navigated: string[] = [];
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementDesignText elementId="SRC-1" onNavigate={(id) => navigated.push(id)} />);
    });

    const markers = Array.from(container.querySelectorAll<HTMLElement>('[data-testid="confirmed-source-open-marker"]'));
    expect(markers).toHaveLength(1);
    expect(markers[0].getAttribute("data-element-id")).toBe("HOST-1");
    expect(markers[0].getAttribute("data-source-id")).toBe("SRC-1");
    expect(markers[0].textContent).toContain("HOST-1");
    expect(markers[0].querySelector('[data-testid="confirmed-source-open-marker-status"]')?.textContent).toBe("(reviewed)");

    await act(async () => {
      markers[0].querySelector<HTMLButtonElement>('[data-testid="confirmed-source-open-marker-target"]')?.click();
    });
    expect(navigated).toEqual(["HOST-1"]);

    // Unmount and render a card with no markers: container is absent.
    act(() => root?.unmount());
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "load_card" ? { ...CARD, confirmed_source_open_markers: [] } : { bindings: [] },
    );
    await mount();
    expect(container.querySelector('[data-testid="confirmed-source-open-markers"]')).toBeNull();
  });
});
