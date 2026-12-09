"use client";

/**
 * useGraphEdits — the one pipeline every edit made on the Editor canvas runs
 * through: patch the local model, call the MCP tool, reload on success, roll
 * back with the server's message on error, and remember the inverse for undo.
 *
 * @implements COM-1101
 */
import { useCallback, useRef, useState, type Dispatch, type SetStateAction } from "react";
import type { WriteToolResult } from "@/edit/types";
import type { ElementSummary, RelationshipEntry } from "@/graph/types";
import { invalidateElementList, reloadElementList } from "@/mcp/elementList";
import { markOwnWrite } from "@/mcp/useSseEvents";

/** MCP client shape used here — `McpClient` or a test double. */
export interface GraphEditClient {
  callToolJson<T = unknown>(tool: string, args: Record<string, unknown>): Promise<T>;
}

/** What `delete` keeps of an element so its inverse can write it back. */
export interface ElementSnapshot extends ElementSummary {
  content?: string;
  /** Relationships other elements had to this one: `[source, relType, role]`. */
  inbound?: [string, string, string][];
}

export type GraphEdit =
  | { kind: "connect"; source: string; relType: string; target: string; role?: string }
  | { kind: "disconnect"; source: string; relType: string; target: string; role?: string }
  | { kind: "rename"; id: string; title: string }
  | { kind: "create"; element: ElementSnapshot }
  | { kind: "delete"; id: string; confirmed: boolean };

type Elements = ElementSummary[] | null;

function patch(elements: ElementSummary[], edit: GraphEdit): ElementSummary[] {
  switch (edit.kind) {
    case "connect":
    case "disconnect":
      return elements.map((el) => {
        if (el.id !== edit.source) return el;
        const kept = (el.relationships?.[edit.relType] ?? []).filter((r) => r.target !== edit.target);
        const entry = { role: edit.role ?? edit.relType, target: edit.target } as RelationshipEntry;
        return {
          ...el,
          relationships: { ...el.relationships, [edit.relType]: edit.kind === "connect" ? [...kept, entry] : kept },
        };
      });
    case "rename":
      return elements.map((el) => (el.id === edit.id ? { ...el, title: edit.title } : el));
    case "create":
      return [...elements.filter((el) => el.id !== edit.element.id), edit.element];
    case "delete":
      return elements.filter((el) => el.id !== edit.id);
  }
}

export interface GraphEdits {
  /** Runs `edit`; resolves `true` when the server accepted it. */
  apply: (edit: GraphEdit) => Promise<boolean>;
  /** Applies the inverse of the last successful edit through the same pipeline. */
  undo: () => Promise<boolean>;
  canUndo: boolean;
  /** The server's message of the last refused edit, verbatim. */
  error: string | null;
  clearError: () => void;
}

/** @implements COM-1101 — apply_graph_edit(edit) */
export function useGraphEdits(
  mcp: GraphEditClient,
  elements: Elements,
  setElements: Dispatch<SetStateAction<Elements>>,
): GraphEdits {
  const elementsRef = useRef(elements);
  elementsRef.current = elements;
  const undoStack = useRef<GraphEdit[]>([]);
  const [canUndo, setCanUndo] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const write = useCallback(
    async (tool: string, args: Record<string, unknown>): Promise<WriteToolResult> => {
      const result = await mcp.callToolJson<WriteToolResult>(tool, args);
      if (result.status === "error") throw new Error(result.message || `${tool} failed`);
      return result;
    },
    [mcp],
  );

  /** Calls the tool(s) of `edit` and returns its inverse. */
  const send = useCallback(
    async (edit: GraphEdit, before: ElementSummary[]): Promise<GraphEdit> => {
      switch (edit.kind) {
        case "connect": {
          markOwnWrite(edit.source);
          const args = { source_id: edit.source, rel_type: edit.relType, target_id: edit.target };
          await write("add_relationship", edit.role ? { ...args, role: edit.role } : args);
          return { ...edit, kind: "disconnect" };
        }
        case "disconnect":
          markOwnWrite(edit.source);
          await write("remove_relationship", {
            source_id: edit.source,
            rel_type: edit.relType,
            target_id: edit.target,
          });
          return { ...edit, kind: "connect" };
        case "rename": {
          const current = before.find((el) => el.id === edit.id);
          markOwnWrite(edit.id);
          await write("write_element", {
            id: edit.id,
            aspect: current?.aspect ?? "",
            element_type: current?.element_type ?? "",
            title: edit.title,
            derived_from: current?.derived_from ?? [],
            // The server does not inherit the parent on update; a child type is refused without it.
            ...(current?.parent ? { parent: current.parent } : {}),
            intent: "update",
          });
          return { kind: "rename", id: edit.id, title: current?.title ?? edit.title };
        }
        case "create": {
          const el = edit.element;
          markOwnWrite(el.id);
          await write("write_element", {
            id: el.id,
            aspect: el.aspect,
            element_type: el.element_type,
            title: el.title,
            status: el.status,
            content: el.content ?? "",
            tags: el.tags ?? [],
            derived_from: el.derived_from ?? [],
            ...(el.parent ? { parent: el.parent } : {}),
            ...(el.attributes && Object.keys(el.attributes).length > 0 ? { attributes: el.attributes } : {}),
            intent: "create",
          });
          // A restored element gets its relationships back, both directions.
          for (const [relType, entries] of Object.entries(el.relationships ?? {})) {
            for (const r of entries) {
              await write("add_relationship", { source_id: el.id, rel_type: relType, target_id: r.target, role: r.role });
            }
          }
          for (const [source, relType, role] of el.inbound ?? []) {
            await write("add_relationship", { source_id: source, rel_type: relType, target_id: el.id, role });
          }
          return { kind: "delete", id: el.id, confirmed: false };
        }
        case "delete": {
          const { project_key, project_path } = await mcp.callToolJson<{ project_key: string; project_path: string }>("get_project_info", {});
          if (!project_key || !project_path) {
            throw new Error("The server did not identify the project for deletion");
          }
          const full = await mcp.callToolJson<ElementSnapshot>("read_element", { element_id: edit.id });
          const summary = before.find((el) => el.id === edit.id);
          const inbound: [string, string, string][] = [];
          for (const el of before) {
            for (const [relType, entries] of Object.entries(el.relationships ?? {})) {
              for (const r of entries) if (r.target === edit.id) inbound.push([el.id, relType, r.role]);
            }
          }
          markOwnWrite(edit.id);
          // @implements COM-1849 -- only the dialog's confirmation bypasses the source guard.
          // An inverse of create has no confirmation to carry.
          await write("delete_element", {
            element_id: edit.id,
            force: edit.confirmed,
            project_key,
            project_path,
          });
          return {
            kind: "create",
            element: { ...(summary as ElementSummary), content: full.content ?? "", inbound },
          };
        }
      }
    },
    [mcp, write],
  );

  const run = useCallback(
    async (edit: GraphEdit, isUndo: boolean): Promise<boolean> => {
      const before = elementsRef.current ?? [];
      setError(null);
      setElements(patch(before, edit));
      try {
        const inverse = await send(edit, before);
        if (!isUndo) undoStack.current.push(inverse);
        setCanUndo(undoStack.current.length > 0);
        invalidateElementList();
        const fresh = await reloadElementList<{ elements: ElementSummary[] }>(mcp);
        setElements(fresh.elements ?? []);
        return true;
      } catch (e: unknown) {
        setElements(before);
        setError(e instanceof Error ? e.message : String(e));
        return false;
      }
    },
    [mcp, send, setElements],
  );

  const apply = useCallback((edit: GraphEdit) => run(edit, false), [run]);

  const undo = useCallback(async () => {
    const inverse = undoStack.current.pop();
    setCanUndo(undoStack.current.length > 0);
    if (!inverse) return false;
    return run(inverse, true);
  }, [run]);

  const clearError = useCallback(() => setError(null), []);

  return { apply, undo, canUndo, error, clearError };
}
