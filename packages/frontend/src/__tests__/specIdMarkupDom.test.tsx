// @vitest-environment jsdom
/**
 * The `data-spec-id` contract, read off a rendered DOM.
 *
 * @implements REQ-006 — "Every screen, widget and control rendered by the
 * spec-editor web UI MUST carry a `data-spec-id` attribute on its root DOM
 * node whose value is the id of the corresponding specification element", and
 * "Nesting MUST mirror the model hierarchy".
 *
 * `specIdMarkup.test.ts` next door drives `scripts/check-spec-id-markup.mjs`,
 * which reads the *sources* — it can say which file and line is wrong, but it
 * reasons about JSX and an import graph, not about nodes. This suite is the
 * other reading of the same two rules: it mounts the real components, asks the
 * resulting document which `data-spec-id` nodes exist, and resolves every one
 * of them against the same model on disk (`loadModel`, imported from the check
 * itself, so there is no second copy of "what the model says" kept by hand).
 *
 * What that catches and the source scan cannot: a marker that never reaches
 * the DOM because the branch carrying it is dead, a wrapper that swallows
 * `...rest` before the attribute lands on an element, and nesting that holds
 * in the JSX of one file but not once the components are actually composed.
 *
 * Scope: the components that mount under jsdom, which is where both levels of
 * the hierarchy rule are visible — screen→widget (`SCR-008` → `WID-007/008/
 * 009`) and widget→control (`WID-014` → `CON-004`). The whole shell composed
 * as the user gets it (`SCR-006` and everything under it) is checked against a
 * real browser and the production bundle by
 * `tests/test_e2e_spec_id_production_build.py`; a hand-built fixture standing
 * in for `pages/index.tsx` here would only ever test the fixture.
 */
import type { ReactNode } from "react";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { ElementDetail } from "@/components/ElementDetail";
import { ElementTree } from "@/components/ElementTree";
import { ValidationPanel } from "@/components/ValidationPanel";
import { AxisMatrix } from "@/components/AxisMatrix";
import { EmptyState, ErrorBanner, LoadingState } from "@/components/ui";
import { registerSection } from "@/shell/registry";

// ── The model, read exactly as the lint check reads it ───────────────────

/** The repository root, found by walking up from the working directory
 * (`packages/frontend`, wherever `npm test` was started) until the check
 * script is underfoot. Not `import.meta.url`: under the jsdom environment
 * this test needs, that is not a `file:` URL. */
function repoRoot(): string {
  for (let dir = process.cwd(); ; dir = dirname(dir)) {
    if (existsSync(join(dir, "scripts", "check-spec-id-markup.mjs")))
      return dir;
    if (dirname(dir) === dir)
      throw new Error(`no repository root above ${process.cwd()}`);
  }
}

const REPO = repoRoot();
const CHECK = join(REPO, "scripts", "check-spec-id-markup.mjs");
const MODEL_DIR = join(REPO, "aspects");

/**
 * The model, as `scripts/check-spec-id-markup.mjs` reads it — its `loadModel`
 * and `UI_TYPES` exports exist for exactly this, so what a rendered id is
 * resolved against here is what the lint check resolves it against, rather
 * than a second reader that can drift from it.
 *
 * Fetched through a child Node process rather than imported: the check is a
 * plain Node script, and the first thing it does is read its own
 * `import.meta.url` as a path — which is not a `file:` URL once Vite has
 * loaded the module for a jsdom test. One subprocess at module load, then
 * every case below works off the result.
 */
function readModel() {
  const dump = `
    import { loadModel, UI_TYPES } from ${JSON.stringify(CHECK)};
    const { elements, containers } = loadModel(${JSON.stringify(MODEL_DIR)});
    process.stdout.write(JSON.stringify({
      types: [...elements.values()].map((e) => [e.id, e.type]),
      containers: [...containers].map(([id, of]) => [id, [...of]]),
      uiTypes: [...UI_TYPES],
    }));
  `;
  const raw = JSON.parse(
    execFileSync(process.execPath, ["--input-type=module", "-e", dump], {
      encoding: "utf8",
    }),
  ) as {
    types: [string, string | null][];
    containers: [string, string[]][];
    uiTypes: string[];
  };
  return {
    /** id → `element_type` ("screen"/"widget"/"control"/anything else). */
    types: new Map(raw.types),
    /** id → every element the model lets it be nested inside. */
    containers: new Map(raw.containers),
    uiTypes: new Set(raw.uiTypes),
  };
}

/** The model is the project's own `aspects/` tree, which is not part of the
 * published repository (it is gitignored); in a checkout without it there is
 * nothing to resolve rendered ids against, so the suites below are skipped
 * rather than crashing every `npm test` run at module load. */
const HAS_MODEL = existsSync(MODEL_DIR);

const { types, containers, uiTypes } = HAS_MODEL
  ? readModel()
  : {
      types: new Map<string, string | null>(),
      containers: new Map<string, string[]>(),
      uiTypes: new Set<string>(),
    };

const ATTR = "data-spec-id";

/**
 * The two rules of REQ-006 that a document can answer, as a list of
 * problems (empty = the markup holds).
 *
 * The hierarchy rule is asked the way the source check asks it: only against
 * containers that are themselves rendered here. An element whose parent
 * screen is not mounted in this test — `WID-004`'s `SCR-002`, say — has no
 * node to sit inside, and demanding one would be reporting the test's own
 * scope rather than the markup.
 */
function auditMarkup(root: ParentNode): string[] {
  const problems: string[] = [];
  const nodes = [...root.querySelectorAll<HTMLElement>(`[${ATTR}]`)];
  const rendered = new Set(nodes.map((node) => node.getAttribute(ATTR)!));

  for (const node of nodes) {
    const id = node.getAttribute(ATTR)!;
    if (!types.has(id)) {
      problems.push(`${id}: no such element in the model`);
      continue;
    }
    const type = types.get(id);
    if (!uiTypes.has(type!)) {
      problems.push(`${id}: a ${type ?? "?"}, not a screen/widget/control`);
      continue;
    }
    const here = [...(containers.get(id) ?? [])].filter((c) => rendered.has(c));
    if (here.length === 0) continue;
    // From the parent, so a node never counts as its own container.
    const inside = here.some((c) =>
      node.parentElement?.closest(`[${ATTR}="${c}"]`),
    );
    if (!inside) problems.push(`${id}: rendered outside ${here.join(" or ")}`);
  }
  return problems;
}

/** The ids this render produced, deduplicated — CON-004 is one control
 * reused once per tree row. */
function renderedIds(root: ParentNode): string[] {
  return [
    ...new Set(
      [...root.querySelectorAll<HTMLElement>(`[${ATTR}]`)].map((n) =>
        n.getAttribute(ATTR)!,
      ),
    ),
  ].sort();
}

/** The marker on the mounted component's own root node — "on its root DOM
 * node", which is the half of the contract `auditMarkup` cannot see. */
function rootMarker(root: HTMLElement): string | null {
  return root.firstElementChild?.getAttribute(ATTR) ?? null;
}

// ── The MCP server the components fetch from ─────────────────────────────

const { mcp, callToolJson } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  const listTools = vi.fn(async () => [{ name: "write_element" }]);
  return { callToolJson, mcp: { callToolJson, listTools } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
// jsdom has no EventSource; the transport has its own tests.
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));

const ELEMENTS = [
  {
    id: "MOD-001",
    aspect: "modules",
    element_type: "module",
    title: "Authentication",
    status: "draft",
  },
  {
    id: "MOD-002",
    aspect: "modules",
    element_type: "module",
    title: "Login",
    status: "approved",
  },
];

/** Answers shaped the way the running server answers — enough of each for
 * the component to reach its loaded state rather than its spinner, which is
 * where the markers under test live. */
const RESPONSES: Record<string, unknown> = {
  list_all_elements: { elements: ELEMENTS },
  read_element: {
    id: "MOD-001",
    title: "Authentication",
    aspect: "modules",
    element_type: "module",
    status: "draft",
    description: "The module under test.",
    parent: null,
    relationships: { depends_on: [{ role: "depends_on", target: "MOD-002" }] },
  },
  get_methodology: { name: "waterfall", version: "1.0", aspects: [] },
  run_metrics: {
    total_elements: 2,
    coverage_ratio: 0.5,
    orphan_elements: 1,
    cross_aspect_relationships: 3,
    aspects: { modules: 2 },
  },
};

(
  globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

async function mount(node: ReactNode) {
  await act(async () => {
    root = createRoot(container);
    root.render(node);
  });
}

function click(el: Element) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

beforeEach(() => {
  // Each test is its own page load: REQ-038's shared
  // `list_all_elements` result is cached until invalidated.
  invalidateElementList();
  callToolJson.mockReset();
  callToolJson.mockImplementation(
    async (tool: string) => RESPONSES[tool] ?? {},
  );
  window.localStorage.clear();
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  vi.restoreAllMocks();
});

// ─────────────────────────────────────────────────────────────────────────

describe.skipIf(!HAS_MODEL)(
  "every rendered screen/widget/control carries a resolvable data-spec-id",
  () => {
    it("ValidationPanel — SCR-008, with its widgets inside it", async () => {
      await mount(<ValidationPanel />);

      expect(rootMarker(container)).toBe("SCR-008");
      expect(renderedIds(container)).toEqual(
        expect.arrayContaining(["WID-007", "WID-008"]),
      );
      expect(auditMarkup(container)).toEqual([]);

      // The third of SCR-008's parts (WID-009) lives behind the metrics tab,
      // so the panel is audited in both of the states it renders.

      const metrics = [
        ...container.querySelectorAll(`[${ATTR}="WID-008"] button`),
      ].find((b) => b.textContent === "Metrics");
      click(metrics!);
      // REQ-039: the metrics are only requested once this tab is opened, so
      // its widgets appear after that one call resolves.
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });

      expect(renderedIds(container)).toContain("WID-009");
      expect(auditMarkup(container)).toEqual([]);
    });

    it("ElementTree — WID-014, with CON-004 on every row it labels", async () => {
      await mount(<ElementTree />);

      expect(rootMarker(container)).toBe("WID-014");
      const ids = renderedIds(container);
      expect(ids).toContain("WID-004"); // the filter box
      expect(ids).toContain("WID-005"); // an aspect header
      expect(ids).toContain("CON-004"); // the shared truncated label
      expect(auditMarkup(container)).toEqual([]);

      // The control appears once per labelled row, and every one of them is
      // inside the widget the model hangs it under.
      const labels = [...container.querySelectorAll(`[${ATTR}="CON-004"]`)];
      expect(labels.length).toBeGreaterThan(1);
      for (const label of labels) {
        expect(label.closest(`[${ATTR}="WID-014"]`)).not.toBeNull();
      }
    });

    it("ElementDetail — WID-115", async () => {
      await mount(<ElementDetail elementId="MOD-001" />);

      expect(rootMarker(container)).toBe("WID-115");
      expect(auditMarkup(container)).toEqual([]);
    });

    it("the shared loading/error/empty states — WID-011", async () => {
      for (const state of [
        <LoadingState key="l" />,
        <ErrorBanner key="e" message="boom" />,
        <EmptyState key="m" message="nothing here" />,
      ]) {
        await mount(state);
        expect(rootMarker(container)).toBe("WID-011");
        expect(auditMarkup(container)).toEqual([]);
        act(() => root.unmount());
      }
    });

    it("the navigation tab strip — WID-012", async () => {
      // A section of the test's own rather than the shell's: the strip reads
      // the live registry, and what is under test is its markup, not which
      // views happen to be registered.
      registerSection({
        id: "spec",
        label: "Spec",
        order: 0,
        views: [
          {
            id: "diagram",
            label: "Diagram",
            tip: "The diagram.",
            timeAxis: "design",
            mediaAxis: "text",
            component: () => null,
          },
        ],
      });

      await mount(<AxisMatrix value="diagram" onChange={() => {}} onOpenInbox={() => {}} />);
      expect(rootMarker(container)).toBe("WID-012");
      expect(auditMarkup(container)).toEqual([]);
    });
  },
);

/**
 * The audit above is only worth its green runs if it can go red, so each way
 * the contract can be broken in a document is driven through it once. These
 * are fixtures on purpose — the point is the check, not the component.
 */
describe.skipIf(!HAS_MODEL)(
  "the DOM audit goes red on markup the model does not back",
  () => {
    it("a marker naming an element the model does not have", async () => {
      await mount(<div data-spec-id="SCR-999" />);
      expect(auditMarkup(container)).toEqual([
        "SCR-999: no such element in the model",
      ]);
    });

    it("a marker naming something that is not a screen/widget/control", async () => {
      await mount(<div data-spec-id="REQ-006" />);
      expect(auditMarkup(container)).toEqual([
        expect.stringContaining("REQ-006: a requirement"),
      ]);
    });

    it("a widget rendered as a sibling of its screen rather than inside it", async () => {
      await mount(
        <>
          <div data-spec-id="SCR-008" />
          <div data-spec-id="WID-007" />
        </>,
      );
      expect(auditMarkup(container)).toEqual([
        "WID-007: rendered outside SCR-008",
      ]);
    });

    it("a control lifted out of the widget it belongs to", async () => {
      await mount(
        <div data-spec-id="WID-014">
          <span data-spec-id="CON-004" />
        </div>,
      );
      expect(auditMarkup(container)).toEqual([]);

      await act(async () => {
        root.render(
          <>
            <div data-spec-id="WID-014" />
            <span data-spec-id="CON-004" />
          </>,
        );
      });
      expect(auditMarkup(container)).toEqual([
        expect.stringContaining("CON-004: rendered outside"),
      ]);
    });
  },
);
