// @vitest-environment jsdom
/** @implements COM-2027 — both diagram engines use the kept MCP tool. */
import { act } from "react";
import { Blob as NodeBlob } from "node:buffer";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { McpProvider } from "@/mcp/McpContext";
import { invalidateElementList } from "@/mcp/elementList";
import { MermaidDiagram } from "../MermaidDiagram";

const mermaid = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async () => ({ svg: '<svg xmlns="http://www.w3.org/2000/svg"></svg>' })),
}));
vi.mock("mermaid", () => ({ default: mermaid }));

let root: Root;
let container: HTMLDivElement;
let requests: Array<{ url: string; method: string; params: { name: string; arguments: Record<string, unknown> } }>;

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  invalidateElementList();
  requests = [];
  vi.stubGlobal("fetch", vi.fn(async (url, options) => {
    const request = JSON.parse(options.body);
    requests.push({ url, ...request });
    // Fail on any unexpected tool; no response for an obsolete name can mask a regression.
    const data = request.params.name === "list_all_elements"
      ? { elements: [{ id: "MOD-001" }] }
      : request.params.name === "generate_diagram"
        ? request.params.arguments.format === "plantuml"
          ? { diagram: "!include _theme.iuml\n@startuml\n@enduml\n", theme_file: "_theme.iuml", theme: "skinparam shadowing false\n" }
          : { diagram: "flowchart TD\nMOD_001[Module]" }
        : undefined;
    if (!data) throw new Error(`Unexpected MCP tool: ${request.params.name}`);
    return { ok: true, json: async () => ({ result: { content: [{ type: "text", text: JSON.stringify(data) }] } }) };
  }));
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.useRealTimers();
});

it("exports the shown selection and downloads the server PlantUML and theme", async () => {
  // @implements COM-2141
  vi.stubGlobal("__SPEC_EDITOR_RELATION_SCOPE__", "external");
  vi.stubGlobal("Blob", NodeBlob);
  const blobs: NodeBlob[] = [];
  const saved: Array<{ name: string; href: string }> = [];
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL(blob: Blob | MediaSource) {
      blobs.push(blob as unknown as NodeBlob);
      return `blob:export-${blobs.length}`;
    }
    static revokeObjectURL = vi.fn();
  });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    saved.push({ name: this.download, href: this.href });
  });
  await act(async () => {
    root.render(<McpProvider><MermaidDiagram aspect="modules" diagramType="class" nodePath="MOD-001" /></McpProvider>);
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  const button = container.querySelector<HTMLButtonElement>('[data-spec-id="CON-180"]')!;
  expect(button).not.toBeNull();
  await act(async () => { button.click(); });
  const diagrams = requests.filter((request) => request.params.name === "generate_diagram");
  const { engine, ...selection } = diagrams[0].params.arguments;
  expect(diagrams[1].params.arguments).toEqual({ ...selection, format: "plantuml" });
  expect(saved.map((file) => file.name)).toEqual(["modules-class.puml", "_theme.iuml"]);
  expect(await blobs[0].text()).toBe("!include _theme.iuml\n@startuml\n@enduml\n");
  expect(await blobs[1].text()).toBe("skinparam shadowing false\n");
  expect(container.querySelector(".error-banner")).toBeNull();
});

describe.each(["web", "vscode"] as const)("%s diagram caller", (host) => {
  it.each(["template", "local_llm"])("renders through generate_diagram with the %s engine", async (engine) => {
    if (engine === "local_llm") vi.stubGlobal("__SPEC_EDITOR_DIAGRAM_ENGINE__", engine);
    vi.stubGlobal("__SPEC_EDITOR_RELATION_SCOPE__", "external");
    if (host === "vscode") {
      vi.stubGlobal("acquireVsCodeApi", vi.fn());
      vi.stubGlobal("loadMermaid", (ready: (api: typeof mermaid) => void) => ready(mermaid));
    }
    await act(async () => {
      root.render(
        <McpProvider>
          <MermaidDiagram aspect="modules" diagramType="class" nodePath="MOD-001" />
        </McpProvider>,
      );
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });

    const diagrams = requests.filter((request) => request.params.name !== "list_all_elements");
    expect(diagrams).toHaveLength(1);
    expect(diagrams[0]).toMatchObject({
      url: host === "vscode" ? "vscode://mcp" : "/api/mcp",
      method: "tools/call",
      params: {
        name: "generate_diagram",
        arguments: {
          aspect: "modules",
          diagram_type: "class",
          engine,
          node_path: "MOD-001",
          relation_scope: "external",
        },
      },
    });
    // @implements REQ-129 — base theme with variables from the CSS properties, in both hosts.
    expect(mermaid.initialize).toHaveBeenCalledWith(expect.objectContaining({
      theme: "base",
      themeVariables: expect.objectContaining({ primaryColor: expect.any(String) }),
    }));
    expect(mermaid.render).toHaveBeenCalledWith("mermaid-modules", "flowchart TD\nMOD_001[Module]");
    expect(container.querySelector("svg")).not.toBeNull();
    expect(container.querySelector(".error-banner")).toBeNull();
  });
});
