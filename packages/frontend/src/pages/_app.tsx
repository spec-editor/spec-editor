import { useEffect } from "react";
import type { AppProps } from "next/app";
import Head from "next/head";
import { McpProvider } from "@/mcp/McpContext";
import { TooltipLayer } from "@/components/Tooltip";
import { installShellGlobal } from "@/shell/shellGlobal";
import { registerSpecSection } from "@/shell/specSection";
import { registerOwnerInboxSection } from "@/shell/ownerInboxSection";
import { registerRunLogSection } from "@/shell/runLogSection";
import { registerWorkspaceSection } from "@/shell/workspaceSection";
import { registerTimelineSection } from "@/shell/timelineSection";
import { retryPluginLoad, startPluginLoad, type PluginLoadResult } from "@/shell/pluginLoader";
import { addPluginLoadNotice, dismissPluginLoadNotice, PluginLoadNotices } from "@/shell/PluginLoadNotice";
import "@/styles/globals.css";
// Global stylesheet for the graph canvas (React Flow) — must be imported
// here, not from a component: Next's Pages Router only allows global CSS
// imports from the custom App.
import "@xyflow/react/dist/style.css";

// ── Phase 11.3a: install `window.__specEditor` + the shell's own Spec
// section at MODULE EVALUATION TIME — i.e. before this file's `App`
// component (or anything else) has rendered even once, and therefore
// unconditionally before `shell/pluginLoader.ts`'s `loadPlugins()` (always
// async — it starts with a `fetch`) could possibly resolve and try to
// `register()` a plugin bundle against `window.__specEditor`. Both calls are
// idempotent, so React Fast Refresh re-running this module body in dev is
// harmless. ─────────────────────────────────────────────────────────────
const shell = installShellGlobal();
registerOwnerInboxSection();
registerSpecSection();
registerRunLogSection();
registerWorkspaceSection();
registerTimelineSection();

export default function App({ Component, pageProps }: AppProps) {
  // Kick off plugin discovery once per app session. Deliberately not
  // awaited here — `loadPlugins` never throws (see its own doc comment);
  // a failure surfaces as a `PluginLoadNotices` entry instead of blocking
  // this component or the page it wraps. `startPluginLoad` also updates
  // `shell.plugins` (== `window.__specEditor.plugins`) in place as it
  // proceeds — `pages/index.tsx`'s pending-view fallback and the e2e
  // suites both read that instead of guessing a fixed delay.
  useEffect(() => {
    let cancelled = false;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let noticeIds: string[] = [];
    const MAX_RECOVERY_RETRIES = 6;
    const RECOVERY_RETRY_DELAY_MS = 5_000;

    const clearNotices = () => {
      for (const id of noticeIds) dismissPluginLoadNotice(id);
      noticeIds = [];
    };

    const handleResults = (results: PluginLoadResult[], retriesLeft: number) => {
      if (cancelled) return;
      const errors = results.filter((r) => r.error);
      if (errors.length === 0) {
        clearNotices();
        return;
      }
      if (noticeIds.length === 0) {
        noticeIds = errors.map((result) => addPluginLoadNotice(`plugin UI failed to load: ${result.error}`));
      }
      if (retriesLeft > 0) {
        retryTimer = setTimeout(() => {
          retryPluginLoad(shell).then((next) => handleResults(next, retriesLeft - 1));
        }, RECOVERY_RETRY_DELAY_MS);
      }
    };

    startPluginLoad(shell).then((results) => handleResults(results, MAX_RECOVERY_RETRIES));
    return () => {
      cancelled = true;
      if (retryTimer !== undefined) clearTimeout(retryTimer);
    };
  }, []);

  return (
    <McpProvider>
      <Head>
        {/* Inline icon: the static export ships no /favicon.ico, and the
            browser's automatic request for it logged a 404 console error
            on every load (seen in the phase 9 acceptance pass). */}
        <link
          rel="icon"
          href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='7' fill='%232563eb'/%3E%3Ccircle cx='8' cy='8' r='3' fill='%23fff'/%3E%3C/svg%3E"
        />
      </Head>
      {/* Single global, event-delegated tooltip layer — see
          `components/Tooltip.tsx`. Any element anywhere with a
          `data-tip="..."` attribute becomes hoverable/focusable for a
          popover after `TOOLTIP_DELAY_MS`; nothing else needs to import
          or wire this up per-control. */}
      <TooltipLayer />
      <PluginLoadNotices />
      <Component {...pageProps} />
    </McpProvider>
  );
}
