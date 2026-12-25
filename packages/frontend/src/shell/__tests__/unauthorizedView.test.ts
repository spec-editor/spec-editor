// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
import { isUnauthorizedView } from "../unauthorizedView";

function resetFlags() {
  const win = window as unknown as Record<string, unknown>;
  delete win.__SPEC_EDITOR_AUTHORIZED_USER__;
  delete win.__SPEC_EDITOR_UNAUTHORIZED_VIEW__;
  delete win.__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__;
}

afterEach(resetFlags);

describe("isUnauthorizedView", () => {
  it("returns false by default", () => {
    expect(isUnauthorizedView()).toBe(false);
  });

  it("returns true when __SPEC_EDITOR_UNAUTHORIZED_VIEW__ is true", () => {
    (window as unknown as Record<string, unknown>).__SPEC_EDITOR_UNAUTHORIZED_VIEW__ = true;
    expect(isUnauthorizedView()).toBe(true);
  });

  it("returns true when __SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__ is set without authorized flag", () => {
    (window as unknown as Record<string, unknown>).__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__ = "snap_123";
    expect(isUnauthorizedView()).toBe(true);
  });

  it("returns false when __SPEC_EDITOR_AUTHORIZED_USER__ is true even on a published snapshot", () => {
    const win = window as unknown as Record<string, unknown>;
    win.__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__ = "snap_123";
    win.__SPEC_EDITOR_UNAUTHORIZED_VIEW__ = true;
    win.__SPEC_EDITOR_AUTHORIZED_USER__ = true;
    expect(isUnauthorizedView()).toBe(false);
  });
});
