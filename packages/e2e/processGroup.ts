/**
 * @implements COM-527
 *
 * Process-group lifecycle for the MCP server(s) `global-setup.ts` spawns:
 * each server is started detached (its own process group, pid === pgid on
 * POSIX), so killing `-pid` reaches the whole group rather than only the
 * immediate child. `killProcessGroup` sends SIGTERM, polls for every pid to
 * actually exit, and escalates to SIGKILL once `graceMs` has elapsed —
 * used both by the signal/exit handlers registered right after spawn (for
 * an aborted run: Ctrl-C, a crash, a timeout) and by `global-teardown.ts`
 * (for a normal run).
 */

function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Sends `signal` to the process group led by `pid` (i.e. `-pid`). A group
 * that already exited (or was never a group leader) is not an error. */
function signalGroup(pid: number, signal: NodeJS.Signals): void {
  try {
    process.kill(-pid, signal);
  } catch {
    // ESRCH — group already gone.
  }
}

/** Kills the process group rooted at `pid`: SIGTERM, wait for it to exit,
 * escalate to SIGKILL after `graceMs` if it hasn't. Resolves once the
 * leader pid is confirmed gone (or immediately if it never existed). */
export async function killProcessGroup(pid: number, graceMs = 5000): Promise<void> {
  if (!pid || !isAlive(pid)) return;
  signalGroup(pid, "SIGTERM");

  const deadline = Date.now() + graceMs;
  while (Date.now() < deadline) {
    if (!isAlive(pid)) return;
    await sleep(100);
  }

  if (isAlive(pid)) {
    signalGroup(pid, "SIGKILL");
    // Give the kernel a moment to reap it; nothing further to escalate to.
    while (isAlive(pid)) {
      await sleep(50);
    }
  }
}

const registeredPids = new Set<number>();
let handlersInstalled = false;

/** Tracks `pid` for cleanup by the abort handlers below. Call right after
 * spawning a detached server so an interrupt arriving before the pid would
 * otherwise be recorded (e.g. in `.fixture/ports.json`) still kills it. */
export function trackServerPid(pid: number): void {
  registeredPids.add(pid);
  installAbortHandlers();
}

async function killAllTracked(): Promise<void> {
  await Promise.all([...registeredPids].map((pid) => killProcessGroup(pid)));
}

function installAbortHandlers(): void {
  if (handlersInstalled) return;
  handlersInstalled = true;

  const onSignal = (signal: NodeJS.Signals) => {
    killAllTracked().finally(() => process.kill(process.pid, signal));
  };
  process.once("SIGINT", () => onSignal("SIGINT"));
  process.once("SIGTERM", () => onSignal("SIGTERM"));
  process.once("uncaughtException", (err) => {
    console.error("global-setup: uncaught exception, killing spawned server groups", err);
    killAllTracked().finally(() => process.exit(1));
  });
  // "exit" handlers must be synchronous, so this is a best-effort SIGKILL of
  // whatever is still tracked and alive — the awaited paths above (signals,
  // uncaughtException, global-teardown) are what actually wait for exit.
  process.once("exit", () => {
    for (const pid of registeredPids) {
      if (isAlive(pid)) signalGroup(pid, "SIGKILL");
    }
  });
}
