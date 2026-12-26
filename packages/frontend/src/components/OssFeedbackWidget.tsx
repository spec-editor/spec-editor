"use client";

/**
 * OssFeedbackWidget — mounts the canonical `@spec-editor/sdk-web` feedback
 * widget directly inside the OSS web shell in local MCP capture mode.
 *
 * When a plugin mounts its own hosted SDK instance
 * (`window.__specEditorProductSdk`) or populates `#shell-widget-dock` —
 * either before mount or asynchronously after mount — this component yields
 * and destroys any local SDK instance so at most one `#spec-editor-sdk-host`
 * shadow-DOM widget host exists in the web UI.
 *
 * @implements COM-029
 * @implements WID-031
 * @implements COM-3201
 */
import { useEffect } from "react";
import {
  init,
  type BreakpointPayload,
  type CaptureResult,
  type FeedbackRequestItem,
  type FeedbackRequestState,
  type SpecEditorSdk,
  type StateData,
  type StateEntity,
} from "@spec-editor/sdk-web";
import { fetchElementList, invalidateElementList } from "@/mcp/elementList";
import { useMcp } from "@/mcp/McpContext";
import { formatWhen } from "@/views/board/DeliveryColumns";

const DOCK_ID = "shell-widget-dock";
export const PRODUCT_SDK_EVENT = "spec-editor:product-sdk";
const FEEDBACK_WIDGET_TAG = "widget-feedback";
const UI_CONTEXT_MARKER = "## UI Context";
const STATE_QUERY_KEYS = [
  "view",
  "time",
  "media",
  "window",
  "filter",
  "aspect",
  "element",
  "search",
  "tab",
];

function hasPluginWidget(): boolean {
  if (typeof window === "undefined") return true;
  const win = window as unknown as Record<string, unknown>;
  if (win.__specEditorProductSdk) return true;
  const dock = document.getElementById(DOCK_ID);
  return Boolean(dock && dock.childElementCount > 0);
}

// @implements COM-029
function watchWindowProductSdk(onActivated: () => void): () => void {
  if (typeof window === "undefined") return () => {};
  const win = window as unknown as Record<string, unknown>;
  const onEvent = () => {
    if (win.__specEditorProductSdk) onActivated();
  };
  window.addEventListener(PRODUCT_SDK_EVENT, onEvent);

  const desc = Object.getOwnPropertyDescriptor(win, "__specEditorProductSdk");
  let hooked = false;
  let current = win.__specEditorProductSdk;
  if (!desc || (desc.configurable && "value" in desc && desc.writable)) {
    try {
      Object.defineProperty(win, "__specEditorProductSdk", {
        configurable: true,
        enumerable: true,
        get() {
          return current;
        },
        set(next: unknown) {
          current = next;
          if (next) {
            onActivated();
          }
        },
      });
      hooked = true;
    } catch {
      hooked = false;
    }
  }

  let cleaned = false;
  return () => {
    if (cleaned) return;
    cleaned = true;
    window.removeEventListener(PRODUCT_SDK_EVENT, onEvent);
    if (hooked) {
      const activeDesc = Object.getOwnPropertyDescriptor(win, "__specEditorProductSdk");
      if (activeDesc && activeDesc.get && activeDesc.configurable) {
        if (current !== undefined) {
          Object.defineProperty(win, "__specEditorProductSdk", {
            value: current,
            writable: true,
            enumerable: true,
            configurable: true,
          });
        } else {
          delete win.__specEditorProductSdk;
        }
      }
    }
  };
}

function collectAppState(): StateData {
  const filters: Record<string, string | number | boolean | null> = {};
  const entities: StateEntity[] = [];
  const pushEntity = (type: string, val: string | null | undefined) => {
    const id = val?.trim();
    if (id && !entities.some((e) => e.type === type && e.id === id)) {
      entities.push({ type, id });
    }
  };
  if (typeof window !== "undefined") {
    const params = new URLSearchParams(window.location.search);
    for (const key of STATE_QUERY_KEYS) {
      const value = params.get(key);
      if (value !== null && value !== "") {
        filters[key] = value;
      }
    }
    pushEntity("element", params.get("element"));
    pushEntity("aspect", params.get("aspect"));
    pushEntity("view", params.get("view"));
    if (window.innerWidth && window.innerHeight) {
      filters.viewport = `${window.innerWidth}x${window.innerHeight}`;
    }
  }
  const revision = process.env.NEXT_PUBLIC_BUILD_REVISION;
  if (revision) filters.build_revision = revision;
  return { entities, filters };
}

function buildSourceContent(payload: BreakpointPayload): string {
  const lines = [payload.note?.trim() || "UI feedback captured from the web UI."];
  lines.push("");
  lines.push("## UI Context");
  if (payload.screen?.route) lines.push(`- Route: \`${payload.screen.route}\``);
  if (payload.screen?.title) lines.push(`- Page title: ${payload.screen.title}`);
  if (payload.screen?.spec_id) lines.push(`- Screen Spec ID: \`${payload.screen.spec_id}\``);
  if (payload.element?.spec_id) lines.push(`- Element Spec ID: \`${payload.element.spec_id}\``);
  if (payload.element?.path) lines.push(`- Selector: \`${payload.element.path}\``);
  if (payload.element?.role) lines.push(`- Element role: \`${payload.element.role}\``);
  if (payload.element?.text) lines.push(`- Element text: ${payload.element.text.slice(0, 200)}`);
  if (payload.element?.bounds) {
    const { x, y, w, h } = payload.element.bounds;
    lines.push(`- Bounds: x=${Math.round(x)}, y=${Math.round(y)}, w=${Math.round(w)}, h=${Math.round(h)}`);
  }
  if (payload.state?.entities && payload.state.entities.length > 0) {
    lines.push(
      `- Active entities: ${payload.state.entities.map((e) => `\`${e.type}:${e.id}\``).join(", ")}`,
    );
  }
  if (payload.state?.filters && Object.keys(payload.state.filters).length > 0) {
    lines.push(`- App state: \`${JSON.stringify(payload.state.filters)}\``);
  }
  const metaParts: string[] = [];
  if (payload.app) metaParts.push(payload.app);
  if (payload.version) metaParts.push(`v=${payload.version}`);
  if (payload.commit) metaParts.push(`commit=${payload.commit}`);
  if (metaParts.length > 0) lines.push(`- App: ${metaParts.join(" ")}`);
  if (payload.session_id) lines.push(`- Session ID: \`${payload.session_id}\``);
  if (payload.captured_at) lines.push(`- Captured at: ${formatWhen(payload.captured_at)}`);
  return lines.join("\n");
}

function buildSourceTitle(payload: BreakpointPayload): string {
  const raw = (payload.note || "").trim().split("\n")[0];
  if (raw) return raw.slice(0, 80);
  if (payload.element?.spec_id) return `UI feedback on ${payload.element.spec_id}`;
  return "UI feedback captured from web shell";
}

function buildSourceAttributes(payload: BreakpointPayload): Record<string, unknown> {
  const attrs: Record<string, unknown> = {};
  const uiPlaceParts = [
    payload.screen?.route,
    payload.element?.spec_id || payload.element?.path,
  ].filter(Boolean);
  if (uiPlaceParts.length > 0) {
    attrs.ui_place = uiPlaceParts.join(" → ");
  }
  const elements: string[] = [];
  const addId = (id: string | null | undefined) => {
    const trimmed = id?.trim();
    if (trimmed && !elements.includes(trimmed)) elements.push(trimmed);
  };
  addId(payload.element?.spec_id);
  addId(payload.screen?.spec_id);
  if (elements.length > 0) {
    attrs.elements = elements;
  }
  return attrs;
}

interface ElementListRow {
  id: string;
  aspect?: string;
  title?: string;
  status?: string;
  parent?: string | null;
  tags?: string[];
  updated_at?: string;
  created_at?: string;
}

function numericId(id: string): number {
  const m = /(\d+)$/.exec(id);
  return m ? Number(m[1]) : 0;
}

function compareNewestFirst(a: ElementListRow, b: ElementListRow): number {
  const ta = a.updated_at || a.created_at || "";
  const tb = b.updated_at || b.created_at || "";
  if (ta && tb && ta !== tb) return tb.localeCompare(ta);
  return numericId(b.id) - numericId(a.id) || b.id.localeCompare(a.id);
}

function mapSourceStatusToRequestState(status: string | undefined): FeedbackRequestState {
  const s = (status || "").toLowerCase();
  if (
    s === "tested" ||
    s === "confirmed" ||
    s === "verified" ||
    s === "implemented" ||
    s === "approved" ||
    s === "done" ||
    s === "released"
  ) {
    return "done";
  }
  if (
    s === "reviewed" ||
    s === "in_progress" ||
    s === "planned" ||
    s === "coding" ||
    s === "review" ||
    s === "blocked"
  ) {
    return "in work";
  }
  return "asked";
}

// @implements COM-029
export function OssFeedbackWidget() {
  const mcp = useMcp();

  useEffect(() => {
    if (typeof window === "undefined" || hasPluginWidget()) return undefined;
    let sdk: SpecEditorSdk | null = null;
    const loadIdentity = async () => {
      const project = await mcp.callToolJson<{ project_key: string; project_path: string }>(
        "get_project_info",
        {},
      );
      return {
        project_key: project.project_key,
        project_path: project.project_path,
      };
    };
    try {
      sdk = init({
        app: "spec-editor",
        captureMode: "local",
        buttonAction: "panel",
        addOwnAction: "pick",
        requestListEnabled: true,
        voteEnabled: false,
        boostEnabled: false,
        hotkey: "Alt+Shift+B",
        button: true,
        note: true,
        version: process.env.NEXT_PUBLIC_BUILD_REVISION,
        commit: process.env.NEXT_PUBLIC_BUILD_COMMIT,
        state: () => collectAppState(),
        onListLocalRequests: async (): Promise<FeedbackRequestItem[]> => {
          const [listResult, searchResult] = await Promise.allSettled([
            fetchElementList<ElementListRow[] | { elements?: ElementListRow[] }>(mcp),
            mcp.callToolJson<{ elements?: ElementListRow[] }>("search_elements", {
              query: UI_CONTEXT_MARKER,
            }),
          ]);
          const byId = new Map<string, ElementListRow>();
          const isActiveSource = (row: ElementListRow | null | undefined): row is ElementListRow =>
            Boolean(
              row &&
                row.id &&
                !row.parent &&
                (!row.aspect || row.aspect === "sources") &&
                (row.status || "").toLowerCase() !== "deprecated",
            );

          if (listResult.status === "fulfilled") {
            const val = listResult.value;
            const rows = Array.isArray(val) ? val : (val?.elements ?? []);
            for (const row of rows) {
              if (isActiveSource(row) && Array.isArray(row.tags) && row.tags.includes(FEEDBACK_WIDGET_TAG)) {
                byId.set(row.id, row);
              }
            }
          }
          if (searchResult.status === "fulfilled") {
            const rows = searchResult.value?.elements ?? [];
            for (const row of rows) {
              if (isActiveSource(row) && !byId.has(row.id)) {
                byId.set(row.id, row);
              }
            }
          }
          if (listResult.status === "rejected" && searchResult.status === "rejected") {
            throw listResult.reason;
          }

          return Array.from(byId.values())
            .sort(compareNewestFirst)
            .map((row) => ({
              id: row.id,
              title: row.title?.trim() || row.id,
              state: mapSourceStatusToRequestState(row.status),
              likes: 0,
              app: "spec-editor",
            }));
        },
        onLocalCapture: async (payload: BreakpointPayload): Promise<CaptureResult | void> => {
          const identity = await loadIdentity();
          const allocated = await mcp.callToolJson<{ id?: string; message?: string }>(
            "allocate_id",
            { ...identity, prefix: "SRC" },
          );
          if (!allocated.id) {
            throw new Error(allocated.message ?? "Could not allocate a source ID");
          }
          const attributes = buildSourceAttributes(payload);
          const result = await mcp.callToolJson<{ status?: string; message?: string }>(
            "write_element",
            {
              ...identity,
              intent: "create",
              id: allocated.id,
              aspect: "sources",
              element_type: "source",
              title: buildSourceTitle(payload),
              content: buildSourceContent(payload),
              status: "draft",
              tags: [FEEDBACK_WIDGET_TAG],
              derived_from: payload.element?.spec_id ? [payload.element.spec_id] : [],
              ...(Object.keys(attributes).length > 0 ? { attributes } : {}),
            },
          );
          if (result.status === "error") {
            throw new Error(result.message ?? "Could not save feedback source");
          }
          invalidateElementList();
          return {
            id: allocated.id,
            deep_links: { web: `?element=${encodeURIComponent(allocated.id)}` },
          };
        },
      });
    } catch {
      sdk = null;
    }
    let observer: MutationObserver | null = null;
    let unwatchProductSdk: (() => void) | null = null;
    const teardownLocalSdk = () => {
      observer?.disconnect();
      observer = null;
      unwatchProductSdk?.();
      unwatchProductSdk = null;
      if (sdk) {
        sdk.destroy();
        sdk = null;
      }
    };
    if (hasPluginWidget()) {
      teardownLocalSdk();
      return undefined;
    }
    if (sdk) {
      unwatchProductSdk = watchWindowProductSdk(() => {
        if (hasPluginWidget()) {
          teardownLocalSdk();
        }
      });
    }
    const dock = document.getElementById(DOCK_ID);
    if (sdk && dock && typeof MutationObserver !== "undefined") {
      observer = new MutationObserver(() => {
        if (hasPluginWidget()) {
          teardownLocalSdk();
        }
      });
      observer.observe(dock, { childList: true });
    }
    return () => {
      teardownLocalSdk();
    };
  }, [mcp]);

  return null;
}
