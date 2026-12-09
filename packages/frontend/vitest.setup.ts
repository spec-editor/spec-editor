// Shared test setup for the frontend project. jsdom has no matchMedia, which
// components read on mount; provide a non-matching stub so tests fail only on
// real defects. The McpProvider is the real one, mounted by the tests that
// render components calling useMcp().
// @implements REQ-419
if (typeof window !== "undefined" && typeof window.matchMedia !== "function") {
  window.matchMedia = (query: string): MediaQueryList => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  });
}

// jsdom has no EventSource; an inert one lets SSE-subscribing components mount.
if (typeof window !== "undefined" && typeof (globalThis as { EventSource?: unknown }).EventSource === "undefined") {
  class InertEventSource {
    onopen = null;
    onmessage = null;
    onerror = null;
    readyState = 0;
    constructor(public url: string) {}
    addEventListener() {}
    removeEventListener() {}
    close() {}
  }
  (globalThis as { EventSource?: unknown }).EventSource = InertEventSource;
}
