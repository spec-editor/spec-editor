/**
 * Unauthorized (public read-only) viewer mode detection.
 *
 * A published snapshot may be opened by an unauthorized (anonymous) user or
 * by an authorized user. Authoring, publishing, and host/operator controls
 * are hidden whenever the current view is unauthorized.
 */
export function isUnauthorizedView(): boolean {
  if (typeof window === "undefined") return false;
  const win = window as unknown as Record<string, unknown>;
  if (win.__SPEC_EDITOR_AUTHORIZED_USER__ === true) return false;
  if (win.__SPEC_EDITOR_UNAUTHORIZED_VIEW__ === true) return true;
  return Boolean(win.__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__);
}
