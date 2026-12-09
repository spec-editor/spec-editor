/** Page-owned overlays appear in both Film's MP4 and the saved caption frames.
 * @implements REQ-284 @implements REQ-285
 */
export function installFilmPresentation(title: string): void {
  const root = document.createElement("div");
  root.id = "release-film";
  root.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:2147483647";
  const cursor = document.createElement("div");
  cursor.dataset.testid = "film-cursor";
  cursor.style.cssText = "position:fixed;left:100px;top:100px;width:30px;height:38px;filter:drop-shadow(1px 2px 2px #333)";
  cursor.innerHTML = '<svg viewBox="0 0 30 38" width="30" height="38"><path d="M3 2 L3 29 L10 22 L16 35 L22 32 L16 20 L27 20 Z" fill="white" stroke="#111" stroke-width="2.5"/></svg>';
  const highlight = document.createElement("div");
  highlight.dataset.testid = "film-highlight";
  highlight.style.cssText = "position:fixed;display:none;box-sizing:border-box;border:4px solid #e87900;border-radius:7px;background:rgba(255,180,0,.14);box-shadow:0 0 0 2px white";
  const caption = document.createElement("div");
  caption.dataset.testid = "film-caption";
  caption.style.cssText = "position:fixed;bottom:32px;left:12%;right:12%;padding:12px 20px;text-align:center;font:600 26px/1.3 system-ui,sans-serif;color:white;background:rgba(0,0,0,.85);border-radius:8px";
  caption.textContent = title;
  root.append(highlight, cursor, caption);
  document.body.append(root);

  const visible = (el: Element) => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth
      && s.display !== "none" && s.visibility !== "hidden" && s.opacity !== "0" && !el.closest("[hidden]");
  };
  let loadingSince: number | null = null;
  const problems = new Set<string>();
  const state = {
    problems,
    mark(el: Element) {
      const r = el.getBoundingClientRect();
      const left = Math.max(4, r.left - 4), top = Math.max(4, r.top - 4);
      Object.assign(highlight.style, { display: "block", left: `${left}px`, top: `${top}px`, width: `${Math.min(innerWidth - 4, r.right + 4) - left}px`, height: `${Math.min(innerHeight - 4, r.bottom + 4) - top}px` });
    },
    /** A click highlight ends with its step. */
    unmark() { highlight.style.display = "none"; },
    caption(text: string) { caption.textContent = text; },
    check(now = performance.now()) {
      for (const el of document.querySelectorAll('[role="alert"]:not(#__next-route-announcer__), .error-state, .error-banner, .element-design-text-error, [data-testid="pipeline-indicator"]:not([data-state="normal"]):not([data-state="pending"]), .alarm-badge')) {
        if (visible(el)) problems.add(`Visible error or alarm: ${el.textContent?.trim()}`);
      }
      for (const el of document.querySelectorAll("button")) {
        if (/^(retry|try again)$/i.test(el.textContent?.trim() ?? "") && visible(el)) problems.add(`Visible recovery button: ${el.textContent}`);
      }
      const pending = new Set([...document.querySelectorAll('[role="progressbar"]:not([aria-valuenow]), [aria-busy="true"], .loading-state, .loading-spinner, [data-testid="design-section-skeleton"], [role="status"]')]
        .filter(el => visible(el) && (el.getAttribute("role") !== "status" || /^loading\b/i.test(el.textContent?.trim() ?? ""))));
      if (!pending.size) loadingSince = null;
      else {
        loadingSince ??= now;
        if (now - loadingSince > 1000) problems.add("Loading exceeded one second");
      }
    },
    stop: () => clearInterval(timer),
  };
  const timer = setInterval(() => state.check(), 50);
  document.addEventListener("pointermove", e => {
    cursor.style.left = `${Math.max(0, Math.min(innerWidth - 30, e.clientX))}px`;
    cursor.style.top = `${Math.max(0, Math.min(innerHeight - 38, e.clientY))}px`;
  }, true);
  document.addEventListener("pointerdown", e => {
    if (e.target instanceof Element) state.mark(e.target.closest("button, a, input, .element-item, [role=button], [data-testid]") ?? e.target);
  }, true);
  (window as unknown as { __releaseFilm: typeof state }).__releaseFilm = state;
}

export interface FilmPresentation {
  problems: Set<string>;
  mark(el: Element): void;
  unmark(): void;
  caption(text: string): void;
  check(now?: number): void;
  stop(): void;
}

declare global {
  interface Window { __releaseFilm: FilmPresentation }
}
