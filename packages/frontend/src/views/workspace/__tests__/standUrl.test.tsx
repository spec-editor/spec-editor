// @vitest-environment jsdom
/**
 * @implements WID-065
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  parseStandEnvFromSearch,
  readStandEnvFromUrl,
  serializeStandEnv,
  useStandEnvUrlState,
  writeStandEnvToUrl,
} from "../standUrl";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("parseStandEnvFromSearch", () => {
  it("is null when the search string is empty", () => {
    expect(parseStandEnvFromSearch("")).toBeNull();
  });

  it("is null when env is absent", () => {
    expect(parseStandEnvFromSearch("?view=workspace&tab=stand")).toBeNull();
  });

  it("reads env when present", () => {
    expect(parseStandEnvFromSearch("?view=workspace&tab=stand&host=HOST-1")).toBe("HOST-1");
  });
});

describe("serializeStandEnv", () => {
  it("round-trips through parseStandEnvFromSearch", () => {
    expect(parseStandEnvFromSearch(serializeStandEnv("HOST-2"))).toBe("HOST-2");
  });

  it("preserves unrelated params already on the search string", () => {
    const result = serializeStandEnv("HOST-2", "?view=workspace&tab=stand");
    const params = new URLSearchParams(result);
    expect(params.get("view")).toBe("workspace");
    expect(params.get("tab")).toBe("stand");
    expect(params.get("host")).toBe("HOST-2");
  });

  it("removes the param for a null envId", () => {
    const result = serializeStandEnv(null, "?view=workspace&tab=stand&host=HOST-1");
    expect(new URLSearchParams(result).has("host")).toBe(false);
  });
});

describe("readStandEnvFromUrl / writeStandEnvToUrl", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/?view=workspace&tab=stand");
  });

  it("reads null when the URL has no env param", () => {
    expect(readStandEnvFromUrl(window)).toBeNull();
  });

  it("writes env to the URL, and reads it back", () => {
    writeStandEnvToUrl("HOST-1", window);
    expect(window.location.search).toContain("host=HOST-1");
    expect(readStandEnvFromUrl(window)).toBe("HOST-1");
  });

  it("replaces rather than pushes a history entry (unlike the tab switch)", () => {
    const before = window.history.length;
    writeStandEnvToUrl("HOST-1", window);
    expect(window.history.length).toBe(before);
  });
});

describe("useStandEnvUrlState", () => {
  let container: HTMLDivElement;
  let root: Root;
  let latest: [string | null, (next: string) => void] | null = null;

  function Host({ ids }: { ids: string[] }) {
    latest = useStandEnvUrlState(ids, window);
    return null;
  }

  beforeEach(() => {
    window.history.replaceState(null, "", "/?view=workspace&tab=stand");
    container = document.createElement("div");
    document.body.appendChild(container);
    act(() => {
      root = createRoot(container);
    });
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    latest = null;
  });

  it("stays null while no environments have loaded yet", () => {
    act(() => {
      root.render(<Host ids={[]} />);
    });
    expect(latest?.[0]).toBeNull();
  });

  it("defaults to the first available id once loaded, with no env on the URL", () => {
    act(() => {
      root.render(<Host ids={["HOST-1", "HOST-2"]} />);
    });
    expect(latest?.[0]).toBe("HOST-1");
    expect(window.location.search).toBe("?view=workspace&tab=stand");
  });

  it("keeps a valid env already on the URL instead of overriding it with the first id", () => {
    window.history.replaceState(null, "", "/?view=workspace&tab=stand&host=HOST-2");
    act(() => {
      root.render(<Host ids={["HOST-1", "HOST-2"]} />);
    });
    expect(latest?.[0]).toBe("HOST-2");
  });

  it("falls back to the first id when the URL's env is not in the available list", () => {
    window.history.replaceState(null, "", "/?view=workspace&tab=stand&host=HOST-GONE");
    act(() => {
      root.render(<Host ids={["HOST-1", "HOST-2"]} />);
    });
    expect(latest?.[0]).toBe("HOST-1");
    expect(window.location.search).toContain("host=HOST-GONE");
  });

  it("writes an explicit selection to the URL", () => {
    act(() => {
      root.render(<Host ids={["HOST-1", "HOST-2"]} />);
    });
    act(() => {
      latest![1]("HOST-2");
    });
    expect(latest?.[0]).toBe("HOST-2");
    expect(window.location.search).toContain("host=HOST-2");
  });

  it("does not push a new history entry when the list resolves or a selection changes", () => {
    const before = window.history.length;
    act(() => {
      root.render(<Host ids={["HOST-1", "HOST-2"]} />);
    });
    act(() => {
      latest![1]("HOST-2");
    });
    expect(window.history.length).toBe(before);
  });
});
