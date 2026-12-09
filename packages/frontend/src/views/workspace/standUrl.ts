"use client";

/**
 * @implements WID-065
 * @implements REQ-190
 *
 * URL persistence for the Workspace stand tab's environment selector
 * (`?view=workspace&tab=stand&host=<id>`, SRC-BUG-064). `replaceState`, not
 * `push`, mirroring the Owner Inbox filters (`views/inbox/inboxFilterUrl.ts`):
 * switching environments refines the current place rather than opening a new
 * one, so Back should not have to step through every environment pick.
 */
import { useCallback, useEffect, useState } from "react";

export const STAND_ENV_PARAM = "host";

/** Read the raw `host` param out of a `location.search`-shaped string, with
 * no validation against the available list — that's `useStandEnvUrlState`'s
 * job, since the available list isn't known until the environment elements
 * have loaded. */
export function parseStandEnvFromSearch(search: string): string | null {
  return new URLSearchParams(search).get(STAND_ENV_PARAM);
}

/** Apply `envId` onto `currentSearch` (any other params already on it, e.g.
 * `?view=workspace&tab=stand`, are preserved untouched); `null` removes the
 * param instead of writing an empty value. */
export function serializeStandEnv(envId: string | null, currentSearch = ""): string {
  const params = new URLSearchParams(currentSearch);
  if (envId) params.set(STAND_ENV_PARAM, envId);
  else params.delete(STAND_ENV_PARAM);
  const serialized = params.toString();
  return serialized ? `?${serialized}` : "";
}

/** Read the `host` param off `win.location.search`; never throws. */
export function readStandEnvFromUrl(win: Window = window): string | null {
  if (!win?.location) return null;
  return parseStandEnvFromSearch(win.location.search);
}

/** Write `envId` into the current URL, replacing the current history entry. */
export function writeStandEnvToUrl(envId: string | null, win: Window = window): void {
  if (!win?.history?.replaceState || !win.location) return;
  const nextSearch = serializeStandEnv(envId, win.location.search);
  const nextUrl = `${win.location.pathname}${nextSearch}${win.location.hash}`;
  try {
    win.history.replaceState(win.history.state, "", nextUrl);
  } catch {
    // Locked-down History API in some embeddings — the selection still
    // applies for the current session, it just won't survive a refresh there.
  }
}

/**
 * React state for the selected environment id. The stand tab's environment
 * list loads asynchronously (`list_all_elements`), so `availableIds` starts
 * empty and is re-checked whenever it changes: a `host` already on the URL
 * wins if it's still a known id, otherwise the usable default is selected.
 * Only an explicit selection writes to the URL (REQ-190).
 */
export function useStandEnvUrlState(
  availableIds: string[],
  win: Window | undefined = typeof window === "undefined" ? undefined : window,
  defaultId: string | null = availableIds[0] ?? null,
): [string | null, (next: string) => void] {
  const [envId, setEnvId] = useState<string | null>(() => (win ? readStandEnvFromUrl(win) : null));

  useEffect(() => {
    if (availableIds.length === 0) return;
    const fromUrl = win ? readStandEnvFromUrl(win) : null;
    const resolved = fromUrl && availableIds.includes(fromUrl) ? fromUrl : defaultId;
    setEnvId((prev) => (prev === resolved ? prev : resolved));
    // availableIds is compared by content, not identity — join() keeps the
    // effect from re-running every render when the caller passes a fresh
    // array with the same ids.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [availableIds.join(","), defaultId, win]);

  const setSelected = useCallback(
    (next: string) => {
      setEnvId(next);
      if (win) writeStandEnvToUrl(next, win);
    },
    [win],
  );

  return [envId, setSelected];
}
