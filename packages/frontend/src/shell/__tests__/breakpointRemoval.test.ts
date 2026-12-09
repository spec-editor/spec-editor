/**
 * @implements CON-006 — the "Remove" action's placement, labelling and
 * mandatory confirmation, as the card menu (CON-002) and the Breakpoint
 * Inspector (CON-003) both read them out of `shell/breakpointRemoval.ts`.
 *
 * The confirm path is covered here as a contract test rather than a UI
 * one: a confirmation must resolve into exactly one of the removal
 * outcome (CON-011) and the failure handling (CON-012), for every way the
 * single `lifecycle_state = removed` write can end, leaving no case where
 * the flow does neither or both.
 */
import { describe, expect, it, vi } from "vitest";
import {
  INSPECTOR_ACTION_DANGER_CLASS,
  MENU_ITEM_DANGER_CLASS,
  REMOVE_LABEL,
  breakpointCardMenuActions,
  breakpointInspectorActions,
  createRemoveFlow,
  removeConfirmation,
  type BreakpointLifecycleState,
  type BreakpointSummary,
} from "../breakpointRemoval";

const STATES: BreakpointLifecycleState[] = ["active", "obsolete"];

function breakpoint(lifecycleState: BreakpointLifecycleState): BreakpointSummary {
  return { id: "BP-7", title: "Checkout total is wrong", lifecycleState };
}

const ENTRY_POINTS = [
  { name: "card menu", actionsFor: breakpointCardMenuActions, dangerClass: MENU_ITEM_DANGER_CLASS },
  { name: "inspector", actionsFor: breakpointInspectorActions, dangerClass: INSPECTOR_ACTION_DANGER_CLASS },
];

describe("Remove action placement (CON-006)", () => {
  for (const { name, actionsFor, dangerClass } of ENTRY_POINTS) {
    for (const state of STATES) {
      it(`offers Remove as the last, separated, destructive entry in the ${name} for an ${state} breakpoint`, () => {
        const entries = actionsFor(breakpoint(state));
        const remove = entries[entries.length - 1];

        expect(remove.id).toBe("remove");
        expect(remove.label).toBe(REMOVE_LABEL);
        // Positional separation: it is the LAST entry, and the only one.
        expect(entries.filter((e) => e.id === "remove")).toHaveLength(1);
        // Visual separation: a divider sits above it, and only above it.
        expect(remove.separatorAbove).toBe(true);
        expect(entries.filter((e) => e.separatorAbove)).toEqual([remove]);
        // Danger styling.
        expect(remove.danger).toBe(true);
        expect(remove.className.split(" ")).toContain(dangerClass);
        // Never acts on its own.
        expect(remove.confirms).toBe(true);
      });
    }

    it(`separates Remove from the reversible entry in the ${name}, whose label follows the state`, () => {
      expect(actionsFor(breakpoint("active")).map((e) => e.label)).toEqual(["Mark obsolete", REMOVE_LABEL]);
      expect(actionsFor(breakpoint("obsolete")).map((e) => e.label)).toEqual(["Restore", REMOVE_LABEL]);
    });
  }

  it("styles only Remove as destructive", () => {
    for (const { actionsFor } of ENTRY_POINTS) {
      for (const state of STATES) {
        const toggle = actionsFor(breakpoint(state))[0];
        expect(toggle.danger).toBe(false);
        expect(toggle.separatorAbove).toBe(false);
      }
    }
  });
});

describe("Remove confirmation copy (CON-006)", () => {
  it("names the breakpoint and states the action cannot be undone", () => {
    const copy = removeConfirmation(breakpoint("active"));
    expect(copy.title).toBe("Remove breakpoint?");
    expect(copy.body).toContain("Checkout total is wrong");
    expect(copy.body).toContain("cannot be undone");
    expect(copy.confirmLabel).toBe(REMOVE_LABEL);
    expect(copy.cancelLabel).toBe("Cancel");
    expect(copy.danger).toBe(true);
    expect(copy.defaultFocus).toBe("cancel");
  });

  it("is identical for an obsolete breakpoint (available in either state)", () => {
    const active = removeConfirmation(breakpoint("active"));
    const obsolete = removeConfirmation(breakpoint("obsolete"));
    expect(obsolete).toEqual(active);
  });
});

function flowWithSpies(persistRemoval: RemoveSpy["persistRemoval"] = vi.fn()) {
  const handlers = {
    persistRemoval,
    onRemoved: vi.fn(),
    onRemovalFailed: vi.fn(),
  };
  return { handlers, flow: createRemoveFlow(handlers) };
}

interface RemoveSpy {
  persistRemoval: (breakpoint: BreakpointSummary) => void | Promise<void>;
}

describe("Remove flow (CON-006)", () => {
  for (const state of STATES) {
    for (const trigger of ["card-menu", "inspector"] as const) {
      it(`opens the confirmation and writes nothing on a single activation from the ${trigger} (${state})`, () => {
        const { handlers, flow } = flowWithSpies();
        const bp = breakpoint(state);

        flow.requestRemoval(bp, trigger);

        expect(flow.getState()).toEqual({ pending: { breakpoint: bp, trigger }, busy: false, failed: null });
        expect(handlers.persistRemoval).not.toHaveBeenCalled();
        expect(handlers.onRemoved).not.toHaveBeenCalled();
        expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
      });
    }
  }

  it("notifies subscribers when the confirmation opens and closes", () => {
    const { flow } = flowWithSpies();
    const listener = vi.fn();
    const unsubscribe = flow.subscribe(listener);

    flow.requestRemoval(breakpoint("active"), "card-menu");
    expect(listener).toHaveBeenCalledTimes(1);
    flow.cancel();
    expect(listener).toHaveBeenCalledTimes(2);

    unsubscribe();
    flow.requestRemoval(breakpoint("active"), "card-menu");
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("cancelling closes the confirmation and writes nothing", () => {
    const { handlers, flow } = flowWithSpies();
    flow.requestRemoval(breakpoint("obsolete"), "inspector");

    flow.cancel();

    expect(flow.getState()).toEqual({ pending: null, busy: false, failed: null });
    expect(handlers.persistRemoval).not.toHaveBeenCalled();
    expect(handlers.onRemoved).not.toHaveBeenCalled();
    expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
  });

  it("never writes without a pending confirmation", async () => {
    const { handlers, flow } = flowWithSpies();

    await flow.confirm();

    expect(handlers.persistRemoval).not.toHaveBeenCalled();
    expect(handlers.onRemoved).not.toHaveBeenCalled();
    expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
  });

  it("hands a confirmed removal to the outcome handler (CON-011) exactly once", async () => {
    const { handlers, flow } = flowWithSpies(vi.fn(async () => {}));
    const bp = breakpoint("active");
    flow.requestRemoval(bp, "card-menu");

    await flow.confirm();

    expect(handlers.persistRemoval).toHaveBeenCalledTimes(1);
    expect(handlers.persistRemoval).toHaveBeenCalledWith(bp);
    expect(handlers.onRemoved).toHaveBeenCalledTimes(1);
    expect(handlers.onRemoved).toHaveBeenCalledWith({ breakpoint: bp, trigger: "card-menu" });
    expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
    expect(flow.getState()).toEqual({ pending: null, busy: false, failed: null });
  });

  it("hands a failed write to the failure handler (CON-012), rejected or thrown", async () => {
    const rejected = new Error("storage unavailable");
    for (const persist of [
      vi.fn(async () => {
        throw rejected;
      }),
      vi.fn(() => {
        throw rejected;
      }),
    ]) {
      const { handlers, flow } = flowWithSpies(persist);
      const bp = breakpoint("obsolete");
      const request = { breakpoint: bp, trigger: "inspector" as const };
      flow.requestRemoval(bp, "inspector");

      await flow.confirm();

      expect(handlers.onRemovalFailed).toHaveBeenCalledTimes(1);
      expect(handlers.onRemovalFailed).toHaveBeenCalledWith(request, rejected);
      expect(handlers.onRemoved).not.toHaveBeenCalled();
      // Closed either way, so the trigger is operable again (CON-012), and
      // the failed write is retained for Retry.
      expect(flow.getState()).toEqual({ pending: null, busy: false, failed: { request, error: rejected } });
    }
  });

  describe("retry and dismiss (CON-012)", () => {
    it("does nothing when there is no failed write to retry", async () => {
      const { handlers, flow } = flowWithSpies();

      await flow.retry();

      expect(handlers.persistRemoval).not.toHaveBeenCalled();
      expect(handlers.onRemoved).not.toHaveBeenCalled();
      expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
    });

    it("dismissing without a failure is a no-op", () => {
      const { flow } = flowWithSpies();
      const before = flow.getState();

      flow.dismissError();

      expect(flow.getState()).toBe(before);
    });

    it("retries the exact same write, without reopening the confirmation, and applies the outcome on success", async () => {
      const error = new Error("storage unavailable");
      const persist = vi
        .fn()
        .mockRejectedValueOnce(error)
        .mockResolvedValueOnce(undefined);
      const { handlers, flow } = flowWithSpies(persist);
      const bp = breakpoint("active");
      flow.requestRemoval(bp, "card-menu");
      await flow.confirm();
      expect(flow.getState().pending).toBeNull();

      await flow.retry();

      expect(persist).toHaveBeenCalledTimes(2);
      expect(persist).toHaveBeenNthCalledWith(2, bp);
      // No second confirmation was ever opened for the retry.
      expect(flow.getState()).toEqual({ pending: null, busy: false, failed: null });
      expect(handlers.onRemoved).toHaveBeenCalledTimes(1);
      expect(handlers.onRemoved).toHaveBeenCalledWith({ breakpoint: bp, trigger: "card-menu" });
      expect(handlers.onRemovalFailed).toHaveBeenCalledTimes(1);
    });

    it("keeps the failure (with the new error) when a retry fails again", async () => {
      const first = new Error("storage unavailable");
      const second = new Error("still unavailable");
      const persist = vi
        .fn()
        .mockRejectedValueOnce(first)
        .mockRejectedValueOnce(second);
      const { handlers, flow } = flowWithSpies(persist);
      const bp = breakpoint("active");
      const request = { breakpoint: bp, trigger: "card-menu" as const };
      flow.requestRemoval(bp, "card-menu");
      await flow.confirm();

      await flow.retry();

      expect(persist).toHaveBeenCalledTimes(2);
      expect(handlers.onRemovalFailed).toHaveBeenNthCalledWith(2, request, second);
      expect(handlers.onRemoved).not.toHaveBeenCalled();
      expect(flow.getState()).toEqual({ pending: null, busy: false, failed: { request, error: second } });
    });

    it("does not stack a second retry while one is in flight", async () => {
      let release: (() => void) | undefined;
      const persist = vi
        .fn()
        .mockRejectedValueOnce(new Error("storage unavailable"))
        .mockImplementationOnce(
          () =>
            new Promise<void>((resolve) => {
              release = resolve;
            }),
        );
      const { handlers, flow } = flowWithSpies(persist);
      const bp = breakpoint("active");
      flow.requestRemoval(bp, "card-menu");
      await flow.confirm();

      const retried = flow.retry();
      expect(flow.getState().busy).toBe(true);

      await flow.retry();
      await flow.dismissError();

      release?.();
      await retried;

      expect(persist).toHaveBeenCalledTimes(2);
      expect(handlers.onRemoved).toHaveBeenCalledTimes(1);
    });

    it("dismissing an error issues no write and leaves the breakpoint in its pre-removal state", async () => {
      const error = new Error("storage unavailable");
      const persist = vi.fn(async () => {
        throw error;
      });
      const { handlers, flow } = flowWithSpies(persist);
      const bp = breakpoint("active");
      flow.requestRemoval(bp, "card-menu");
      await flow.confirm();

      flow.dismissError();

      expect(flow.getState()).toEqual({ pending: null, busy: false, failed: null });
      expect(handlers.onRemoved).not.toHaveBeenCalled();
      expect(persist).toHaveBeenCalledTimes(1);
    });
  });

  it("wraps a non-Error rejection so the failure handler always gets an Error", async () => {
    const { handlers, flow } = flowWithSpies(
      vi.fn(async () => {
        throw "offline";
      }),
    );
    flow.requestRemoval(breakpoint("active"), "card-menu");

    await flow.confirm();

    const [, error] = handlers.onRemovalFailed.mock.calls[0];
    expect(error).toBeInstanceOf(Error);
    expect((error as Error).message).toBe("offline");
  });

  it("leaves no gap: every confirmation ends in exactly one of the two handlers", async () => {
    const outcomes: Array<{ persist: () => void | Promise<void>; expected: "removed" | "failed" }> = [
      { persist: () => undefined, expected: "removed" },
      { persist: async () => undefined, expected: "removed" },
      {
        persist: () => {
          throw new Error("boom");
        },
        expected: "failed",
      },
      {
        persist: async () => {
          throw new Error("boom");
        },
        expected: "failed",
      },
    ];

    for (const { persist, expected } of outcomes) {
      const { handlers, flow } = flowWithSpies(vi.fn(persist));
      flow.requestRemoval(breakpoint("active"), "card-menu");

      await flow.confirm();

      const calls = handlers.onRemoved.mock.calls.length + handlers.onRemovalFailed.mock.calls.length;
      expect(calls).toBe(1);
      expect(handlers.onRemoved.mock.calls.length === 1 ? "removed" : "failed").toBe(expected);
    }
  });

  it("does not stack a second confirmation while the write is in flight", async () => {
    let release: (() => void) | undefined;
    const persist = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    const { handlers, flow } = flowWithSpies(persist);
    const bp = breakpoint("active");
    flow.requestRemoval(bp, "card-menu");

    const confirmed = flow.confirm();
    expect(flow.getState().busy).toBe(true);

    flow.requestRemoval(breakpoint("obsolete"), "inspector");
    flow.cancel();
    await flow.confirm();
    expect(flow.getState().pending).toEqual({ breakpoint: bp, trigger: "card-menu" });

    release?.();
    await confirmed;

    expect(persist).toHaveBeenCalledTimes(1);
    expect(handlers.onRemoved).toHaveBeenCalledTimes(1);
  });
});
