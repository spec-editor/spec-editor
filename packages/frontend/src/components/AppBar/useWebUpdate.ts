"use client";

/**
 * The page's side of the web update (`GET`/`POST /api/update` of `spec-editor ui`).
 * Only that server injects the session, so any other host asks nothing. The page
 * reads the server's release result and never the package index.
 *
 * @implements WID-162
 */
import { useCallback, useEffect, useState } from "react";
import { uiText } from "@/config/uiPresentation";

export interface UpdateStatus {
  state: "idle" | "waiting" | "updating" | "restarting" | "failed" | "refused";
  installed?: string;
  newer?: string | null;
  notes_url?: string | null;
  running_work?: string[];
  message?: string;
  output?: string;
  commands?: string[];
}

export const IDLE_POLL_MS = 30_000;
export const ACTIVE_POLL_MS = 1_000;
const DONE_KEY = "specEditor.updatedTo";
const ACTIVE = ["waiting", "updating", "restarting"];

function updateSession(): string | undefined {
  return (window as unknown as { __SPEC_EDITOR_UPDATE_SESSION__?: string }).__SPEC_EDITOR_UPDATE_SESSION__;
}

// @implements WID-162.show_update_button
export function useWebUpdate() {
  const [status, setStatus] = useState<UpdateStatus | null>(null);
  /** The version an update under way moves to; null when none is. */
  const [target, setTarget] = useState<string | null>(null);
  const [offline, setOffline] = useState(false);
  const [updatedTo, setUpdatedTo] = useState<string | null>(null);

  useEffect(() => {
    const done = window.sessionStorage.getItem(DONE_KEY);
    if (!done) return;
    window.sessionStorage.removeItem(DONE_KEY);
    setUpdatedTo(done);
  }, []);

  useEffect(() => {
    if (!updateSession()) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      let next: UpdateStatus | null = null;
      try {
        const response = await fetch("/api/update", { cache: "no-store" });
        if (response.ok) next = await response.json();
      } catch {
        // The server is restarting; a later poll reconnects.
      }
      if (stopped) return;
      setOffline(!next);
      if (next) {
        if (target && next.installed === target) {
          // The restarted server serves a new page and a new session.
          window.sessionStorage.setItem(DONE_KEY, target);
          window.location.reload();
          return;
        }
        setStatus(next);
        if (!ACTIVE.includes(next.state)) setTarget(null);
        else if (next.newer) setTarget(next.newer);
      }
      timer = setTimeout(poll, target ? ACTIVE_POLL_MS : IDLE_POLL_MS);
    };
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [target]);

  const start = useCallback(async (version: string, now: boolean) => {
    try {
      const response = await fetch("/api/update", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Spec-Editor-Session": updateSession() ?? "" },
        body: JSON.stringify({ package: "spec-editor", version, now }),
      });
      const answer = (await response.json()) as UpdateStatus;
      setStatus((previous) => ({ ...previous, message: "", output: "", commands: [], ...answer }));
      if (ACTIVE.includes(answer.state)) setTarget(version);
    } catch {
      setStatus((previous) => ({ ...previous, state: "failed", message: uiText("updateRequestFailed") }));
    }
  }, []);

  return { status, target, offline, updatedTo, start };
}
