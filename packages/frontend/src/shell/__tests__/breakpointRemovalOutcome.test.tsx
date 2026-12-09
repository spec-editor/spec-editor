// @vitest-environment jsdom
/**
 * Integration test for CON-011's outcome end to end: a Breakpoints Column
 * plus a deep-linkable Inspector, both driven by the real shell contract —
 * the transition guard and single-field write
 * (`shell/breakpointLifecycleState.ts`), the confirm flow
 * (`shell/breakpointRemoval.ts`), the inspector-close/deep-link-clear pair
 * and the read-only removed record (`shell/breakpointRemovedState.ts`), and
 * the panel it renders (`components/breakpoints/RemovedBreakpointPanel.tsx`).
 *
 * @implements CON-011 — the two clauses `breakpointLifecycleBoard.test.tsx`
 * does not reach because it never opens an Inspector: confirming Remove on
 * the breakpoint the Inspector currently shows closes it and clears
 * `?breakpoint=<id>` from the URL, and a FRESH mount whose URL already names
 * a removed id renders the read-only "This breakpoint was removed" state
 * over the retained context instead of a 404 — together with the column
 * clauses (every lifecycle filter, the inbox count) already covered there,
 * so this is the one flow that exercises the outcome as a user would see it
 * rather than as isolated units.
 *
 * A harness, not the Pipeline view / Breakpoint Inspector themselves — those
 * render from a plugin bundle this tree does not carry — but built from
 * the same shell contract every such view is required to render from.
 */
import { act, useCallback, useMemo, useState, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  ACTIVE_LIFECYCLE_STATE,
  REMOVED_LIFECYCLE_STATE,
  createBreakpointLifecycleStore,
  isListedOnBoard,
  readLifecycleState,
  validateTransition,
  writeLifecycleState,
  type BreakpointLifecycleClient,
  type BreakpointRecordFields,
  type BreakpointRecordLifecycleState,
} from "@/shell/breakpointLifecycleState";
import {
  applyRemovalToInspector,
  breakpointFromSearch,
  isRemovedBreakpoint,
  type RemovedBreakpointRecord,
} from "@/shell/breakpointRemovedState";
import { RemovedBreakpointPanel } from "@/components/breakpoints/RemovedBreakpointPanel";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// ── the fake store — a row carries everything a removal must retain ───────

interface Row extends BreakpointRecordFields {
  id: string;
  title: string;
  capturedContext: RemovedBreakpointRecord["capturedContext"];
  screenshotUrl: string;
  transcript: RemovedBreakpointRecord["transcript"];
  occurrences: RemovedBreakpointRecord["occurrences"];
  lifecycle_state: BreakpointRecordLifecycleState;
}

function row(id: string, title: string, state: BreakpointRecordLifecycleState): Row {
  return {
    id,
    title,
    capturedContext: [
      { label: "Screen", value: "SCR-013 Pipeline" },
      { label: "Element", value: `WID-019 / ${id}` },
    ],
    screenshotUrl: `/blobs/${id}.png`,
    transcript: [{ id: `${id}-t1`, author: "owner", text: "the total ignores the discount" }],
    occurrences: [{ id: `${id}-o1`, at: "2026-09-20T10:00:00Z" }],
    lifecycle_state: state,
  };
}

function toRecord(r: Row): RemovedBreakpointRecord {
  const { id, title, capturedContext, screenshotUrl, transcript, occurrences } = r;
  return { id, title, capturedContext, screenshotUrl, transcript, occurrences };
}

interface Db {
  rows: Record<string, Row>;
}

function db(): Db {
  return {
    rows: {
      "BP-1": row("BP-1", "Checkout total is wrong", "active"),
      "BP-9": row("BP-9", "Stale price badge", "removed"),
    },
  };
}

function client(store: Db): BreakpointLifecycleClient {
  const callToolJson = async (_tool: string, args: Record<string, unknown>) => {
    const id = String(args.id);
    const previous = readLifecycleState(store.rows[id]);
    store.rows[id] = writeLifecycleState(store.rows[id], validateTransition(previous, REMOVED_LIFECYCLE_STATE)) as Row;
    return { id, lifecycle: REMOVED_LIFECYCLE_STATE, previous, changed: previous !== REMOVED_LIFECYCLE_STATE };
  };
  return { callToolJson } as unknown as BreakpointLifecycleClient;
}

// ── the harness app: a column plus a deep-linkable inspector ──────────────

function App({ store }: { store: Db }): ReactElement {
  const [showObsolete] = useState(false);
  const [, setVersion] = useState(0);
  const [openId, setOpenId] = useState<string | null>(() => breakpointFromSearch(window.location.search));

  const refresh = useCallback(() => setVersion((v) => v + 1), []);
  const lifecycleStore = useMemo(() => createBreakpointLifecycleStore(client(store)), [store]);

  const rows = Object.values(store.rows);
  const listed = rows.filter((r) => isListedOnBoard(readLifecycleState(r), showObsolete));
  const activeCount = rows.filter((r) => readLifecycleState(r) === ACTIVE_LIFECYCLE_STATE).length;

  function openInspector(id: string) {
    window.history.pushState(null, "", `/?breakpoint=${id}`);
    setOpenId(id);
  }

  async function confirmRemove(id: string) {
    await lifecycleStore.removeBreakpoint(id);
    const outcome = applyRemovalToInspector(openId, id, window);
    setOpenId(outcome.openBreakpointId);
    refresh();
  }

  const openRow = openId ? store.rows[openId] : null;

  return (
    <div>
      <span data-testid="inbox-count">{activeCount}</span>
      <div data-testid="cards">
        {listed.map((r) => (
          <div key={r.id} data-testid={`card-${r.id}`}>
            <button type="button" data-testid={`open-${r.id}`} onClick={() => openInspector(r.id)}>
              Open
            </button>
            <button type="button" data-testid={`remove-${r.id}`} onClick={() => void confirmRemove(r.id)}>
              Remove
            </button>
          </div>
        ))}
      </div>
      {openRow ? (
        isRemovedBreakpoint(readLifecycleState(openRow)) ? (
          <RemovedBreakpointPanel record={toRecord(openRow)} />
        ) : (
          <div data-testid={`inspector-open-${openRow.id}`}>{openRow.title}</div>
        )
      ) : null}
    </div>
  );
}

// ── fixture ─────────────────────────────────────────────────────────────

let container: HTMLDivElement;
let root: Root | undefined;

function render(ui: ReactElement) {
  act(() => {
    root = createRoot(container);
    root.render(ui);
  });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  window.history.pushState(null, "", "/");
});

const byTestId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
async function click(id: string) {
  await act(async () => {
    byTestId(id)!.click();
  });
}

describe("removing the breakpoint an open Inspector shows (CON-011)", () => {
  it("closes the inspector, clears ?breakpoint=<id>, and drops the card everywhere", async () => {
    const store = db();
    render(<App store={store} />);

    await click("open-BP-1");
    expect(byTestId("inspector-open-BP-1")).not.toBeNull();
    expect(window.location.search).toBe("?breakpoint=BP-1");

    await click("remove-BP-1");

    // The inspector closed...
    expect(byTestId("inspector-open-BP-1")).toBeNull();
    expect(container.querySelector('[data-testid^="inspector-open-"]')).toBeNull();
    expect(container.querySelector('[data-testid^="bp-removed-"]')).toBeNull();
    // ...and the URL no longer names it.
    expect(window.location.search).toBe("");
    // The card left the board and the inbox count dropped.
    expect(byTestId("card-BP-1")).toBeNull();
    expect(byTestId("inbox-count")!.textContent).toBe("0");
    expect(readLifecycleState(store.rows["BP-1"])).toBe(REMOVED_LIFECYCLE_STATE);
  });

  it("leaves an inspector open on a different breakpoint untouched", async () => {
    const store = db();
    store.rows["BP-2"] = row("BP-2", "Another one", "active");
    render(<App store={store} />);

    await click("open-BP-2");
    await click("remove-BP-1");

    expect(byTestId("inspector-open-BP-2")).not.toBeNull();
    expect(window.location.search).toBe("?breakpoint=BP-2");
  });
});

describe("a fresh deep link to a removed breakpoint (CON-011)", () => {
  it("renders the read-only removed state with its retained context instead of a 404", () => {
    const store = db();
    window.history.pushState(null, "", "/?breakpoint=BP-9");

    render(<App store={store} />);

    const panel = byTestId("bp-removed-BP-9");
    expect(panel).not.toBeNull();
    expect(panel!.getAttribute("data-spec-id")).toBe("CON-011");
    expect(container.querySelector('[data-testid^="inspector-open-"]')).toBeNull();
    // The retained context, screenshot and transcript are on screen, not an
    // error/empty state.
    expect(panel!.textContent).toContain("SCR-013 Pipeline");
    expect(panel!.textContent).toContain("the total ignores the discount");
    expect(byTestId("bp-removed-screenshot")?.getAttribute("src")).toBe("/blobs/BP-9.png");
    // It is still nowhere on the board itself.
    expect(byTestId("card-BP-9")).toBeNull();
  });

  it("renders the exact record a removal left behind, unchanged", async () => {
    const store = db();
    render(<App store={store} />);

    await click("open-BP-1");
    const before = toRecord(store.rows["BP-1"]);
    await click("remove-BP-1");

    window.history.pushState(null, "", "/?breakpoint=BP-1");
    act(() => {
      root!.unmount();
      root = createRoot(container);
      root.render(<App store={store} />);
    });

    const panel = byTestId("bp-removed-BP-1");
    expect(panel).not.toBeNull();
    expect(panel!.textContent).toContain(before.capturedContext[0].value);
    expect(panel!.textContent).toContain(before.transcript[0].text);
    expect(byTestId("bp-removed-screenshot")?.getAttribute("src")).toBe(before.screenshotUrl);
  });
});
