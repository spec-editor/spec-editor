// @vitest-environment jsdom
/** @implements CON-136 */
import { act, type ComponentProps } from "react";
import { createRoot } from "react-dom/client";
import { expect, test, vi } from "vitest";
import { Inspector } from "../../../../../plugins/atlas/src/ui/Inspector";
import { KnowledgeSourceContext } from "../../../../../plugins/atlas/src/sources/source-context";
import type { KnowledgeSource } from "../../../../../plugins/atlas/src/sources/knowledge-source";
import { indexGraph } from "../../../../../plugins/atlas/src/graph";

vi.mock("../../../../../plugins/atlas/src/voice/providers", () => ({ recordPcm: vi.fn() }));

test("model discussion tabs stay available without an element selection", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const snapshot = { revision: "test", elements: [], relationships: [], aspects: [] } as unknown as ComponentProps<typeof Inspector>["snapshot"];
  const source = {
    discuss: {
      render: vi.fn(() => <p>The model discussion</p>),
      subscribe: vi.fn(() => () => {}),
    },
  } as unknown as KnowledgeSource;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const noop = () => {};
  try {
    await act(async () => root.render(<KnowledgeSourceContext.Provider value={source}>
      <Inspector snapshot={snapshot} index={indexGraph(snapshot)} selection={null}
        reveal={noop} openAspect={noop} openElement={noop} currentGroup={null}
        uml={{ profileId: "test", standard: "test", sourceRevision: "test", elements: [], relationships: [], diagnostics: [] }}
        bpmn={{ profileId: "test", standard: "test", sourceRevision: "test", processes: [], diagnostics: [] }}
        er={{ profileId: "test", sourceRevision: "test", entities: [], relationships: [], omittedRecords: [], diagnostics: [] }}
        group={null} atlas={null} openTile={noop} connections={null} connectionFocus={{ groupId: null, token: 0 }}
        close={noop} scoped={null} lens={new Map()} inspectLinks={noop}
        discussionRequest={{ elementId: null, token: 1 }}/>
    </KnowledgeSourceContext.Provider>));
    expect(container.textContent).toContain("The model discussion");
    const content = container.querySelectorAll<HTMLButtonElement>('[role="tab"]')[1];
    await act(async () => content.click());
    const discuss = [...container.querySelectorAll<HTMLButtonElement>('[role="tab"]')].find(tab => tab.textContent?.startsWith("Discuss"));
    expect(discuss).toBeDefined();
    await act(async () => discuss!.click());
    expect(container.textContent).toContain("The model discussion");
    expect(source.discuss!.render).toHaveBeenLastCalledWith(null, expect.any(Object));
  } finally {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  }
});
