import http from "node:http";
import { EventEmitter } from "node:events";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { waitForHttp } from "./stand.js";

let alive: boolean;
beforeEach(() => {
  vi.useFakeTimers();
  alive = true;
  vi.spyOn(process, "kill").mockImplementation(() => {
    if (!alive) throw Object.assign(new Error("exited"), { code: "ESRCH" });
    return true;
  });
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

/** @implements REQ-200 — EADDRINUSE must never attach a demo to an old stand. */
it("does not accept an older server's HTTP response before its own child has bound", async () => {
  const get = vi.spyOn(http, "get");
  const waiting = waitForHttp(24001, 60000, 123, () => false);
  const failed = expect(waiting).rejects.toThrow("pid 123) exited before answering");
  expect(get).not.toHaveBeenCalled();
  alive = false;
  await vi.advanceTimersByTimeAsync(300);
  await failed;
  expect(get).not.toHaveBeenCalled();
});

it("probes HTTP after the child reports readiness", async () => {
  let ready = false;
  const get = vi.spyOn(http, "get").mockImplementation(((_options: unknown, response: (res: unknown) => void) => {
    queueMicrotask(() => response({ resume: vi.fn() }));
    return new EventEmitter();
  }) as typeof http.get);
  const waiting = waitForHttp(51001, 60000, 123, () => ready);
  expect(get).not.toHaveBeenCalled();
  ready = true;
  await vi.advanceTimersByTimeAsync(300);
  await waiting;
  expect(get).toHaveBeenCalledOnce();
  expect(get.mock.calls[0][0]).toMatchObject({ port: 51001 });
});

it("rejects a child that exits while an HTTP response is in flight", async () => {
  vi.spyOn(http, "get").mockImplementation(((_options: unknown, response: (res: unknown) => void) => {
    queueMicrotask(() => {
      alive = false;
      response({ resume: vi.fn() });
    });
    return new EventEmitter();
  }) as typeof http.get);
  await expect(waitForHttp(51001, 60000, 123, () => true)).rejects.toThrow("exited before answering");
});
