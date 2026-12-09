import type { Page } from "@playwright/test";
import { mcpHeaders } from "./helpers.js";

/**
 * @implements COM-609
 *
 * The paid-element check of the oss e2e run: names of screens, tabs, buttons
 * and commands that belong to a directory plugin and so must never be shown
 * or listed when the plugin directory is absent.
 */
export const PAID_ELEMENTS = {
  /** Visible captions of tabs, buttons and menu items. */
  captions: ["Delivery", "Agents", "Ops", "Remote", "Regenerate the spec"],
  /** `data-testid` of paid screens. */
  screens: ["delivery-board", "view-agents", "view-ops", "view-remote"],
  /** MCP tool names of paid commands. */
  commands: ["delivery", "agents", "ops_timeline", "coder_dispatch"],
};

/** Paid screens, tabs, buttons that the page shows right now. */
export async function paidOnPage(page: Page): Promise<string[]> {
  return page.evaluate(({ captions, screens }) => {
    const found: string[] = [];
    const visible = (el: Element) => {
      const r = (el as HTMLElement).getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    };
    for (const id of screens) {
      for (const el of document.querySelectorAll(`[data-testid="${id}"]`)) {
        if (visible(el)) found.push(`screen ${id}`);
      }
    }
    for (const el of document.querySelectorAll('button, [role="tab"], [role="menuitem"], a')) {
      // A sort header of the trace report names a column of the model's own delivery_state attribute, not a paid screen.
      if (el.closest('[data-testid="trace-report"] th')) continue;
      const text = (el.textContent ?? "").trim();
      if (captions.includes(text) && visible(el)) found.push(`control "${text}"`);
    }
    return found;
  }, { captions: PAID_ELEMENTS.captions, screens: PAID_ELEMENTS.screens });
}

/** Paid commands the MCP server lists. */
export async function paidCommands(mcpPort: number): Promise<string[]> {
  const res = await fetch(`http://127.0.0.1:${mcpPort}/mcp`, {
    method: "POST",
    headers: mcpHeaders(),
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} }),
  });
  const json = (await res.json()) as { result?: { tools?: Array<{ name: string }> } };
  const names = (json.result?.tools ?? []).map((t) => t.name);
  return names.filter((n) => PAID_ELEMENTS.commands.includes(n)).map((n) => `command ${n}`);
}

/** Throws naming every paid screen, tab, button or command found. */
export async function assertNoPaidElements(page: Page, mcpPort: number): Promise<void> {
  const found = [...new Set([...(await paidOnPage(page)), ...(await paidCommands(mcpPort))])];
  if (found.length) throw new Error(`paid elements shown under the oss profile: ${found.join("; ")}`);
}
