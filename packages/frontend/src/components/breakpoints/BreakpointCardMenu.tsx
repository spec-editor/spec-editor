"use client";

/**
 * BreakpointCardMenu — a breakpoint card's kebab menu in the Breakpoints
 * Column (WID-019). Entry order, labels, styling and the divider all come
 * from `shell/breakpointRemoval`'s action model, which the Breakpoint
 * Inspector's secondary actions render from too, so the two surfaces cannot
 * drift apart.
 *
 * @implements CON-002 — the "Breakpoint actions" trigger and the menu it
 * opens: activating the trigger opens a `role="menu"` of exactly the two
 * entries the current lifecycle state calls for and selects nothing, opens no
 * inspector and touches no URL; Arrow Up/Down move between entries, Home/End
 * jump to first/last, Escape (or a click outside) closes the menu and returns
 * focus to the trigger; entries are disabled while a lifecycle request is in
 * flight. Its post-action half — "after any completed action the menu closes
 * and focus moves on" — is the `completedAction` prop below and
 * `shell/breakpointPostActionFocus.ts`: the menu closes without touching
 * focus, because by then focus belongs to the column's handoff, which is the
 * only thing that knows which card is next.
 *
 * @implements CON-005 — the obsolete-toggle entry: FIRST in the menu, its
 * label re-resolved from the breakpoint's current `lifecycle_state` by
 * `lifecycleToggleLabel()` on every render, and a single activation
 * dispatching the shared `onObsoleteToggle` handler with the breakpoint id and
 * the activated menu item — the node focus returns to once the confirmation
 * step closes. Activation does not close the menu: the confirmation is not a
 * completed action, and the entry has to stay mounted to be focusable again.
 */

import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";
import {
  MENU_SEPARATOR_CLASS,
  breakpointCardMenuActions,
  type BreakpointSummary,
} from "@/shell/breakpointRemoval";
import { obsoleteToggleRequest, type ObsoleteToggleHandler } from "@/shell/breakpointObsoleteToggle";
import { BREAKPOINT_ID_ATTR, type BreakpointActionCompletion } from "@/shell/breakpointPostActionFocus";

/** The token of the menu currently open, or `null` when none is — module-
 * level, shared by every mounted `BreakpointCardMenu`, so opening one card's
 * menu (CON-002) closes whichever other one was open. */
let openMenuToken: string | null = null;
const openMenuListeners = new Set<() => void>();

function emitOpenMenuChange(): void {
  for (const listener of openMenuListeners) listener();
}

function openCardMenu(token: string): void {
  if (openMenuToken === token) return;
  openMenuToken = token;
  emitOpenMenuChange();
}

function closeCardMenu(token: string): void {
  if (openMenuToken !== token) return;
  openMenuToken = null;
  emitOpenMenuChange();
}

function subscribeOpenMenu(listener: () => void): () => void {
  openMenuListeners.add(listener);
  return () => openMenuListeners.delete(listener);
}

let nextCardMenuToken = 0;

/** One token per mounted menu, so "is this one open?" is a comparison
 * rather than a count kept locally. */
function useCardMenuOpen(): [boolean, (next: boolean) => void] {
  const tokenRef = useRef<string | null>(null);
  tokenRef.current ??= `bp-card-menu-${++nextCardMenuToken}`;
  const token = tokenRef.current;
  const isOpen = useSyncExternalStore(
    subscribeOpenMenu,
    () => openMenuToken === token,
    () => openMenuToken === token,
  );
  const setOpen = useCallback((next: boolean) => (next ? openCardMenu(token) : closeCardMenu(token)), [token]);
  // A card can leave the board while its menu is open — marking a
  // breakpoint obsolete usually does exactly that — and an unmounted menu
  // must not keep the next one from opening.
  useEffect(() => () => closeCardMenu(token), [token]);
  return [isOpen, setOpen];
}

export interface BreakpointCardMenuProps {
  breakpoint: BreakpointSummary;
  /** CON-005's action handler, the same one the inspector dispatches to. */
  onObsoleteToggle: ObsoleteToggleHandler;
  /** CON-006's entry point: opens the removal confirmation, writes nothing. */
  onRemove: (breakpoint: BreakpointSummary, trigger: HTMLElement) => void;
  /** A lifecycle write is in flight — entries are disabled so a second
   * activation cannot stack on top of it. */
  busy?: boolean;
  /** The column's last COMPLETED action (`useBreakpointPostActionFocus`).
   * When a new one names this breakpoint the menu closes — a completed
   * action, unlike the confirmation step, is the end of the interaction.
   * Focus is deliberately left alone: the column hands it to the next
   * remaining card, or to its header (CON-002). */
  completedAction?: BreakpointActionCompletion | null;
}

export function BreakpointCardMenu({
  breakpoint,
  onObsoleteToggle,
  onRemove,
  busy = false,
  completedAction = null,
}: BreakpointCardMenuProps) {
  const [open, setOpen] = useCardMenuOpen();
  const root = useRef<HTMLDivElement | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const items = useRef<(HTMLButtonElement | null)[]>([]);
  // Labels are read on every render, so they follow lifecycle_state.
  const actions = breakpointCardMenuActions(breakpoint);

  function close({ restoreFocus }: { restoreFocus: boolean }) {
    setOpen(false);
    if (restoreFocus) trigger.current?.focus();
  }

  // The first entry takes focus when the menu opens, so the keyboard-only
  // path never lands on the popup itself.
  useEffect(() => {
    if (open) items.current[0]?.focus();
  }, [open]);

  // CON-002's post-action clause: a COMPLETED action ends the interaction,
  // so the menu it was taken from closes. Keyed on the signal changing, not
  // on its contents, so the same action completing twice closes the menu
  // twice; focus stays with the column's handoff.
  const seenCompletion = useRef(completedAction);
  useEffect(() => {
    if (completedAction === seenCompletion.current) return;
    seenCompletion.current = completedAction;
    if (completedAction?.breakpointId === breakpoint.id) setOpen(false);
  }, [completedAction, breakpoint.id]);

  // A click outside closes the menu without acting on anything.
  useEffect(() => {
    if (!open) return;
    function onPointerDown(e: MouseEvent) {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [open]);

  function onMenuKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    const focusable = items.current.filter((item): item is HTMLButtonElement => item !== null);
    const at = focusable.indexOf(document.activeElement as HTMLButtonElement);
    const move = (index: number) => {
      e.preventDefault();
      focusable[(index + focusable.length) % focusable.length]?.focus();
    };
    if (e.key === "Escape") {
      e.preventDefault();
      close({ restoreFocus: true });
    } else if (e.key === "ArrowDown") move(at + 1);
    else if (e.key === "ArrowUp") move(at - 1);
    else if (e.key === "Home") move(0);
    else if (e.key === "End") move(focusable.length - 1);
  }

  function activate(actionId: string, element: HTMLButtonElement) {
    if (actionId === "lifecycle-toggle") {
      onObsoleteToggle(obsoleteToggleRequest(breakpoint, "card-menu", element));
    } else {
      onRemove(breakpoint, element);
    }
  }

  return (
    <div
      className="bp-card-menu"
      data-spec-id="CON-002"
      ref={root}
      // Every click and focus move here — the trigger, the popup, the
      // items — is sealed off from the card underneath, which selects
      // itself on either (CON-002: opening this menu selects nothing).
      onFocus={(e) => e.stopPropagation()}
      {...{ [BREAKPOINT_ID_ATTR]: breakpoint.id }}
    >
      <button
        type="button"
        className="bp-card-menu-trigger"
        // Which card's trigger this is, for the column's post-action focus
        // handoff: it reads the remaining triggers in column order and gives
        // focus to the one that took the acting card's place.
        {...{ [BREAKPOINT_ID_ATTR]: breakpoint.id }}
        aria-label="Breakpoint actions"
        aria-haspopup="menu"
        aria-expanded={open}
        ref={trigger}
        // The card underneath is what a click here must never reach: it
        // selects the card and can open the inspector, which the trigger
        // (CON-002) is not allowed to cause.
        onClick={(e) => {
          e.stopPropagation();
          setOpen(!open);
        }}
        data-testid="bp-card-menu-trigger"
        data-tip="Lifecycle actions for this breakpoint."
      >
        ⋯
      </button>
      {open ? (
        <div className="bp-card-menu-popup" onKeyDown={onMenuKeyDown}>
          <div role="menu" aria-label="Breakpoint actions" className="bp-card-menu-list">
            {actions.map((action, index) => {
              // One set of props, two call sites: `data-spec-id` has to be a
              // literal for the REQ-006 lint check to read it, and only the
              // reversible entry is CON-005.
              const props = {
                type: "button" as const,
                role: "menuitem",
                tabIndex: -1,
                className: action.className,
                disabled: busy,
                "data-testid": `bp-card-menu-${action.id}`,
                ref: (element: HTMLButtonElement | null) => {
                  items.current[index] = element;
                },
                onClick: (e: React.MouseEvent<HTMLButtonElement>) => activate(action.id, e.currentTarget),
                children: action.label,
              };
              return (
                <div key={action.id} style={{ display: "contents" }}>
                  {action.separatorAbove ? <div className={MENU_SEPARATOR_CLASS} role="separator" /> : null}
                  {action.id === "lifecycle-toggle" ? (
                    <button
                      {...props}
                      data-spec-id="CON-005"
                      data-tip="Changes this breakpoint's lifecycle state. Nothing is deleted, and it can be undone."
                    />
                  ) : (
                    <button {...props} data-tip="Detaches this breakpoint from the board, after a confirmation." />
                  )}
                </div>
              );
            })}
          </div>
        </div>
      ) : null}
    </div>
  );
}
