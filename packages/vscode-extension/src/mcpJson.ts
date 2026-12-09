/**
 * @implements COM-1000
 * @implements COM-1001
 * @implements COM-1321
 * Pure logic of the extension's _ensureMcpJson (no VS Code dependency).
 */

export interface McpJsonDeps {
  /** Runs the spec-editor binary with args; returns its stdout, throws on failure. */
  run(command: string, args: string[]): string;
}

/**
 * Delegates to the shared `spec-editor mcp install` (COM-1321) for the
 * claude-code client of the workspace, so there is one writer of the entry.
 * Returns the output of the command, or undefined when nothing was changed.
 */
export function ensureMcpJson(
  wsRoot: string,
  command: string,
  deps: McpJsonDeps,
): string | undefined {
  const out = deps.run(command, [
    "mcp", "install", "--client", "claude-code", "-p", wsRoot,
  ]);
  const m = /^claude-code: (written|would write) \((.+)\)$/m.exec(out);
  return m ? m[2] : undefined;
}
