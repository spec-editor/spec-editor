/** Bound a whole read, including reads shared with other panels (REQ-190). An aborted `signal` ends the read at once. */
export function readWithDeadline<T>(read: Promise<T>, source: string, timeoutMs: number, signal?: AbortSignal): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const stop = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
    };
    const onAbort = () => {
      stop();
      reject(new Error(`${source} was cancelled`));
    };
    const timer = setTimeout(() => {
      stop();
      reject(new Error(`${source} did not answer within ${timeoutMs / 1000} s`));
    }, timeoutMs);
    signal?.addEventListener("abort", onAbort, { once: true });
    read.then(resolve, reject).finally(stop);
  });
}
