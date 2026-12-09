// @vitest-environment jsdom
/**
 * @implements SCR-020
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  parseWorkspaceTabFromSearch,
  pushWorkspaceTabToUrl,
  readWorkspaceTabFromUrl,
  serializeWorkspaceTab,
  useWorkspaceTabUrlState,
  type WorkspaceTab,
} from "../workspaceUrl";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("parseWorkspaceTabFromSearch", () => {
  it("falls back to stand when the search string is empty", () => {
    expect(parseWorkspaceTabFromSearch("")).toBe("stand");
  });

  it("falls back to stand when tab is absent", () => {
    expect(parseWorkspaceTabFromSearch("?view=workspace")).toBe("stand");
  });

  it("falls back to stand for an unrecognized tab value", () => {
    expect(parseWorkspaceTabFromSearch("?view=workspace&tab=bogus")).toBe("stand");
  });

  it("parses each known tab", () => {
    for (const tab of ["stand", "files", "agents", "remote"] as WorkspaceTab[]) {
      expect(parseWorkspaceTabFromSearch(`?view=workspace&tab=${tab}`)).toBe(tab);
    }
  });
});

describe("serializeWorkspaceTab", () => {
  it("round-trips through parseWorkspaceTabFromSearch", () => {
    expect(parseWorkspaceTabFromSearch(serializeWorkspaceTab("agents"))).toBe("agents");
  });

  it("preserves unrelated params already on the search string", () => {
    const result = serializeWorkspaceTab("files", "?view=workspace&element=q-1");
    const params = new URLSearchParams(result);
    expect(params.get("view")).toBe("workspace");
    expect(params.get("element")).toBe("q-1");
    expect(params.get("tab")).toBe("files");
  });
});

describe("readWorkspaceTabFromUrl / pushWorkspaceTabToUrl", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/?view=workspace");
  });

  it("reads the default tab when the URL has no tab param", () => {
    expect(readWorkspaceTabFromUrl(window)).toBe("stand");
  });

  it("pushes the tab to the URL, and reads it back", () => {
    pushWorkspaceTabToUrl("remote", window);
    expect(window.location.search).toContain("tab=remote");
    expect(readWorkspaceTabFromUrl(window)).toBe("remote");
  });

  it("pushes a new history entry (Back must be able to return to the previous tab)", () => {
    const before = window.history.length;
    pushWorkspaceTabToUrl("files", window);
    expect(window.history.length).toBe(before + 1);
  });

  it("does not push a duplicate entry when the tab is already active", () => {
    pushWorkspaceTabToUrl("agents", window);
    const before = window.history.length;
    pushWorkspaceTabToUrl("agents", window);
    expect(window.history.length).toBe(before);
  });
});

describe("useWorkspaceTabUrlState", () => {
  let container: HTMLDivElement;
  let root: Root;
  let latest: [WorkspaceTab, (next: WorkspaceTab) => void] | null = null;

  function Host() {
    latest = useWorkspaceTabUrlState(window);
    return null;
  }

  beforeEach(() => {
    window.history.replaceState(null, "", "/?view=workspace");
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

  it("hydrates from the URL on mount", () => {
    window.history.replaceState(null, "", "/?view=workspace&tab=agents");
    act(() => {
      root.render(<Host />);
    });
    expect(latest?.[0]).toBe("agents");
  });

  it("falls back to stand when the URL has no tab param", () => {
    act(() => {
      root.render(<Host />);
    });
    expect(latest?.[0]).toBe("stand");
  });

  it("pushes to the URL when the active tab changes", () => {
    act(() => {
      root.render(<Host />);
    });
    act(() => {
      latest![1]("files");
    });
    expect(latest?.[0]).toBe("files");
    expect(window.location.search).toContain("tab=files");
  });

  it("restores the previous tab on popstate (the browser Back button)", () => {
    act(() => {
      root.render(<Host />);
    });
    act(() => {
      latest![1]("files");
    });
    act(() => {
      latest![1]("remote");
    });
    expect(latest?.[0]).toBe("remote");

    // jsdom's `history.back()` does not reliably dispatch `popstate` in
    // this environment, so the browser's own Back navigation is simulated
    // the way it actually presents to a listener: the URL moves back to
    // the previously pushed entry, then a `popstate` event fires.
    act(() => {
      window.history.replaceState(null, "", "/?view=workspace&tab=files");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(latest?.[0]).toBe("files");
  });
});
