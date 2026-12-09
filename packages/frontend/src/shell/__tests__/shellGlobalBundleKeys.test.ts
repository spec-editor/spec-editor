/** @implements COM-1506 — the shell global satisfies the Atlas plugin's host-globals contract (validateHostGlobals). */
import { describe, expect, it } from "vitest";
import { installShellGlobal } from "../shellGlobal";
import { validateHostGlobals } from "../../../../../plugins/atlas/src/plugin/host-globals";

describe("shell global bundle keys", () => {
  it("passes the Atlas host-globals validation, xyflow being the ui.reactFlow instance", () => {
    const shell = installShellGlobal();
    expect(() => validateHostGlobals(shell)).not.toThrow();
    expect(shell.xyflow).toBe(shell.ui.reactFlow);
  });
});

describe("reactFlow full module", () => {
  it("gives ui.reactFlow the host @xyflow/react module and React the host React", async () => {
    const shell = installShellGlobal();
    expect(shell.ui.reactFlow).toBe(await import("@xyflow/react"));
    expect(shell.React).toBe(await import("react"));
  });
});
