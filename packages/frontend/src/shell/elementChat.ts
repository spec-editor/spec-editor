"use client";

/**
 * shell/elementChat.ts — a request to open the element chat for an element
 * with a given agent, set by the Owner Inbox and consumed by the element card.
 *
 * @implements CON-045
 */
import { useSyncExternalStore } from "react";
import type { McpClient } from "@/mcp/McpClient";

export interface ElementChatRequest {
  elementId: string;
  agent: string;
  question: string;
}

/** Resolve the product manager's registry key before opening an Inbox chat.
 * @implements CON-045
 */
export async function requestInboxElementChat(
  mcp: Pick<McpClient, "callToolJson">,
  elementId: string,
  question: string,
): Promise<void> {
  const { agents = [] } = await mcp.callToolJson<{ agents?: { key: string; role: string }[] }>(
    "spec_editor_system", { command: "list_agents" },
  );
  const manager = agents.find((agent) => agent.role === "analysis-coordinator");
  if (!manager?.key) throw new Error("The agent registry has no product manager.");
  requestElementChat({ elementId, agent: manager.key, question });
}

let request: ElementChatRequest | null = null;
const listeners = new Set<() => void>();

export function requestElementChat(next: ElementChatRequest | null): void {
  request = next;
  for (const l of listeners) l();
}

export function useElementChatRequest(): ElementChatRequest | null {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => request,
    () => request,
  );
}
