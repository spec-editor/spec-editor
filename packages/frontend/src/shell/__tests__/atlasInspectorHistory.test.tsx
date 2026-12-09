// @vitest-environment jsdom
/** @implements REQ-208 */
import { act, Profiler, type ComponentProps } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { Inspector } from "../../../../../plugins/atlas/src/ui/Inspector";
import { KnowledgeSourceContext } from "../../../../../plugins/atlas/src/sources/source-context";
import type { KnowledgeSource } from "../../../../../plugins/atlas/src/sources/knowledge-source";
import type { ElementDetail } from "../../../../../plugins/atlas/src/contracts";
import { indexGraph } from "../../../../../plugins/atlas/src/graph";

vi.mock("../../../../../plugins/atlas/src/voice/providers", () => ({ recordPcm: vi.fn() }));

it("never shows a previous element's history while the new detail is loading", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const elements = ["MOD-1", "MOD-2"].map(id => ({ id, aspect: "modules", elementType: "module", title: id, status: "draft", tags: [], children: [], parent: null, sourcePath: `${id}.md` }));
  const snapshot = { revision: "test", elements, relationships: [], aspects: [] } as unknown as ComponentProps<typeof Inspector>["snapshot"];
  let finish!: (value: ElementDetail) => void;
  const source = { element: vi.fn((id: string) => id === "MOD-1"
    ? Promise.resolve({ provenance: { created: { ts: "yesterday", agent: "first-author" }, changed: { ts: "today", agent: "first-author" } } })
    : new Promise<ElementDetail>(resolve => { finish = resolve; })) } as unknown as KnowledgeSource;
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const noop = () => {};
  const secondElementFrames: string[] = [];
  const render = (id: string) => <Profiler id="inspector" onRender={() => {
    if (host.querySelector(".selected-id")?.textContent === "MOD-2")
      secondElementFrames.push(host.querySelector('[data-testid="inspector-history"]')?.textContent ?? "");
  }}><KnowledgeSourceContext.Provider value={source}>
    <Inspector snapshot={snapshot} index={indexGraph(snapshot)} selection={{ kind: "element", id }}
      reveal={noop} openAspect={noop} openElement={noop} currentGroup={null}
      uml={{ profileId: "test", standard: "test", sourceRevision: "test", elements: [], relationships: [], diagnostics: [] }}
      bpmn={{ profileId: "test", standard: "test", sourceRevision: "test", processes: [], diagnostics: [] }}
      er={{ profileId: "test", sourceRevision: "test", entities: [], relationships: [], omittedRecords: [], diagnostics: [] }}
      group={null} atlas={null} openTile={noop} connections={null} connectionFocus={{ groupId: null, token: 0 }}
      close={noop} scoped={null} lens={new Map()} inspectLinks={noop}/>
  </KnowledgeSourceContext.Provider></Profiler>;
  try {
    await act(async () => root.render(render("MOD-1")));
    expect(host.querySelector('[data-testid="inspector-history"]')?.textContent).toContain("first-author");
    await act(async () => root.render(render("MOD-2")));
    expect(host.querySelector(".selected-id")?.textContent).toBe("MOD-2");
    expect(host.querySelector('[data-testid="inspector-history"]')).toBeNull();
    expect(secondElementFrames.every(text => !text.includes("first-author"))).toBe(true);
    await act(async () => finish({ provenance: { created: { ts: "now", agent: "second-author" }, changed: { ts: "now", agent: "second-author" } } } as unknown as ElementDetail));
    expect(host.querySelector('[data-testid="inspector-history"]')?.textContent).toContain("second-author");
    expect(host.textContent).not.toContain("first-author");
  } finally {
    act(() => root.unmount());
    host.remove();
    vi.unstubAllGlobals();
  }
});
