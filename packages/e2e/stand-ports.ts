import net from "node:net";

/** @implements REQ-220 — workers derive their two ports from this run's range. */
export function standPorts(workerIndex: number): { mcpPort: number; frontendPort: number } {
  const base = Number(process.env.E2E_PORT_BASE);
  if (!Number.isInteger(base) || base < 1 || !Number.isInteger(workerIndex) || workerIndex < 0 || base + 2 * workerIndex + 1 > 65535) {
    throw new Error("the e2e stand needs a valid run port range and worker index");
  }
  return { mcpPort: base + 2 * workerIndex, frontendPort: base + 2 * workerIndex + 1 };
}

function listen(port: number): Promise<net.Server> {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(port, "127.0.0.1", () => resolve(server));
  });
}

/**
 * Choose a free range for the whole invocation, including every worker.
 * Different verification copies have separate run.sh locks; a fixed base
 * made them accept each other's servers after EADDRINUSE (REQ-200).
 * Hold every probe until the entire range has been checked, then release
 * it for the worker servers. An explicitly configured base must be free.
 */
export async function allocateStandPortBase(workers: number, requestedBase?: number): Promise<number> {
  const count = 2 * workers;
  if (!Number.isInteger(workers) || workers < 1 || count > 65535 ||
      (requestedBase !== undefined && (!Number.isInteger(requestedBase) || requestedBase < 1 || requestedBase + count - 1 > 65535))) {
    throw new Error("invalid e2e worker count or E2E_PORT_BASE");
  }
  for (let attempt = 0; attempt < 20; attempt++) {
    const probes: net.Server[] = [];
    try {
      const first = await listen(requestedBase ?? 0);
      probes.push(first);
      const base = (first.address() as net.AddressInfo).port;
      if (base + count - 1 > 65535) continue;
      for (let offset = 1; offset < count; offset++) probes.push(await listen(base + offset));
      return base;
    } catch (error) {
      if (requestedBase !== undefined || (error as NodeJS.ErrnoException).code !== "EADDRINUSE") throw error;
    } finally {
      await Promise.all(probes.map(server => new Promise<void>((resolve, reject) => {
        server.close(error => error ? reject(error) : resolve());
      })));
    }
  }
  throw new Error(`could not allocate ${count} consecutive ports for the e2e run`);
}

function isFree(port: number): Promise<boolean> {
  return listen(port).then(
    (server) => new Promise<boolean>((resolve) => server.close(() => resolve(true))),
    () => false,
  );
}

/**
 * @implements REQ-236 -- a restarted worker has the same index and so the same
 * ports as its predecessor, whose server may still be exiting: wait up to
 * `waitMs` for both to be released, else pick two free ports.
 */
export async function claimStandPorts(
  workerIndex: number,
  waitMs = 15_000,
): Promise<{ mcpPort: number; frontendPort: number }> {
  const preferred = standPorts(workerIndex);
  const deadline = Date.now() + waitMs;
  for (;;) {
    if ((await isFree(preferred.mcpPort)) && (await isFree(preferred.frontendPort))) return preferred;
    if (Date.now() >= deadline) break;
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  // Probe both together: releasing one ephemeral port before asking for the
  // next can give both servers the same port.
  const base = await allocateStandPortBase(1);
  return { mcpPort: base, frontendPort: base + 1 };
}
