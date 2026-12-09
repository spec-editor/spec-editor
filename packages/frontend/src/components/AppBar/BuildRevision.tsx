/**
 * @implements REQ-219 — the build the UI is served from: bundle snapshot id and build time
 * on line 1, commit on line 2. Shown only in the hint of the theme button (WID-107).
 */
function text(value: string | undefined): string {
  return value && value.trim() ? value : "unknown";
}

export function buildInfo() {
  return {
    snapshot: text(process.env.NEXT_PUBLIC_BUILD_REVISION),
    builtAt: text(process.env.NEXT_PUBLIC_BUILD_TIME),
    commit: text(process.env.NEXT_PUBLIC_BUILD_COMMIT),
  };
}

export function buildHint(): string {
  const info = buildInfo();
  return `Snapshot ${info.snapshot} · Built ${info.builtAt}\nCommit ${info.commit}`;
}
