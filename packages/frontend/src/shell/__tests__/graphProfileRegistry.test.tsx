/** @implements COM-1094 */
import { describe, expect, it, vi } from "vitest";
import { registerGraphProfile, registerNodeRenderer, resolveGraphProfiles } from "../registry";

const P = (id: string, aspect: string) => ({ id, aspect, label: id });

describe("graph profile registry", () => {
  it("rejects a conflicting profile id with a console error", () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    registerGraphProfile(P("dup", "a"));
    registerGraphProfile(P("dup", "b"));
    expect(err).toHaveBeenCalledTimes(1);
    err.mockRestore();
  });

  it("rejects a conflicting node renderer key", () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    registerNodeRenderer("k", () => null);
    registerNodeRenderer("k", () => null);
    expect(err).toHaveBeenCalledTimes(1);
    err.mockRestore();
  });

  it("plugin profile beats visual hint beats derived default", () => {
    const derived = [P("d-a", "a"), P("d-b", "b"), P("d-c", "c")];
    const hints = [P("h-a", "a"), P("h-b", "b")];
    const plugin = [P("p-a", "a")];
    const ids = resolveGraphProfiles(plugin, hints, derived).map((p) => p.id).sort();
    expect(ids).toEqual(["h-b", "d-c", "p-a"].sort());
  });
});
