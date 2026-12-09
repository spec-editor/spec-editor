"use client";

/**
 * shell/PluginLoadNotice.tsx — the small, dismissible, non-blocking notice
 * a failed plugin load surfaces ("plugin UI failed to load: …"), per phase
 * 11.3a's brief. Mounted once from `pages/_app.tsx`, alongside every page.
 */
import { useSyncExternalStore } from "react";

export interface Notice {
  id: string;
  message: string;
}

let notices: Notice[] = [];
const listeners = new Set<() => void>();
let nextId = 0;

function emit(): void {
  for (const l of listeners) l();
}

export function addPluginLoadNotice(message: string): string {
  const id = String(++nextId);
  notices = [...notices, { id, message }];
  emit();
  return id;
}

export function dismissPluginLoadNotice(id: string): void {
  dismiss(id);
}

function dismiss(id: string): void {
  notices = notices.filter((n) => n.id !== id);
  emit();
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

function getSnapshot(): Notice[] {
  return notices;
}

export function PluginLoadNotices() {
  const current = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  if (current.length === 0) return null;
  return (
    <div className="plugin-load-notices" data-testid="plugin-load-notices">
      {current.map((n) => (
        <div key={n.id} className="plugin-load-notice" role="status">
          <span>{n.message}</span>
          <button
            type="button"
            className="plugin-load-notice-dismiss"
            onClick={() => dismiss(n.id)}
            aria-label="Dismiss"
            data-tip="Dismiss this notice."
          >
            ✕
          </button>
        </div>
      ))}
    </div>
  );
}
