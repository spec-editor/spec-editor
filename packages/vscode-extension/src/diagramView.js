/** @implements COM-2080 — settle_diagram_view, including stalled frontend startup. */
(function (root) {
  "use strict";
  function settleDiagramView(doc, postMessage, options = {}) {
    const deadlineMs = options.deadlineMs ?? 5000;
    const Observer = doc.defaultView.MutationObserver;
    let area, target, observer, timer, state, cleanupArea, errorBox, deadline;
    let mountedView = false;

    function stop() {
      clearTimeout(timer);
      observer?.disconnect();
    }
    function finish(next, text) {
      if (state !== "pending") return;
      state = next;
      stop();
      target.dataset.diagramState = next;
      if (next === "drawn") {
        options.onDrawn?.(area);
        postMessage({ type: "diagramReady", svgCount: area.querySelectorAll("svg").length });
      } else if (next === "empty") {
        // The frontend mounts the drawing area only while nothing is selected.
        const box = errorBox = doc.createElement("div");
        box.className = "diagram-empty-state";
        box.setAttribute("role", "status");
        box.textContent = "Select an element or part to draw its diagram.";
        box.style.cssText = "position:absolute;inset:0;z-index:20;padding:24px;background:var(--vscode-editor-background,#1e1e1e);color:var(--vscode-editor-foreground,#ddd)";
        target.appendChild(box);
        postMessage({ type: "diagramEmpty" });
      } else {
        const box = errorBox = doc.createElement("div");
        box.className = "diagram-terminal-error";
        box.setAttribute("role", "alert");
        box.textContent = "Diagram error: " + (text || "The diagram could not be drawn. Try opening the view again.");
        box.style.cssText = "position:" + (target === doc.documentElement ? "fixed" : "absolute") + ";inset:0;z-index:20;padding:24px;background:var(--vscode-editor-background,#1e1e1e);color:var(--vscode-editor-foreground,#ddd)";
        (target === doc.documentElement ? (doc.body || target) : target).appendChild(box);
        postMessage({ type: "diagramError", message: box.textContent });
      }
    }
    function check() {
      if (state !== "pending" || !area) return;
      const error = area.querySelector(".error-banner, .error-state, [role='alert']");
      if (error?.textContent.trim()) finish("error", error.textContent.trim().slice(0, 200));
      else if (area.querySelector("svg:not([aria-roledescription='error'])")) finish("drawn");
    }
    function mount() {
      const next = doc.querySelector(".diagram-area");
      const center = doc.querySelector(".panel-center");
      if (next || center) mountedView = true;
      // The bridge runs before React. A stalled bootstrap has no drawing area,
      // so it needs a deadline too. Once another menu section mounts, leave it
      // alone; a selected diagram keeps its deadline even before its area exists.
      const nextTarget = next || (center
        ? (center.getAttribute("data-view-id") === "diagram" && !center.querySelector(".element-card") ? center : undefined)
        : (mountedView ? undefined : doc.documentElement));
      if (next === area && nextTarget === target) return;
      const keepDeadline = state === "pending" && (target === doc.documentElement || target === center);
      stop();
      cleanupArea?.();
      cleanupArea = undefined;
      errorBox?.remove();
      errorBox = undefined;
      if (target) delete target.dataset.diagramState;
      area = next;
      target = nextTarget;
      state = undefined;
      if (!target) return;
      state = "pending";
      target.dataset.diagramState = state;
      if (!keepDeadline) deadline = Date.now() + deadlineMs;
      timer = setTimeout(() => finish(area ? "empty" : "error"), Math.max(0, deadline - Date.now()));
      if (target !== doc.documentElement) target.style.position = "relative";
      if (area) {
        observer = new Observer(check);
        observer.observe(area, { childList: true, subtree: true, characterData: true });
        cleanupArea = options.onArea?.(area);
      }
      check();
    }
    // Navigation may mount another diagram later. There is no periodic work;
    // the per-diagram observer and deadline are stopped at either terminal state.
    const navigation = new Observer(mount);
    navigation.observe(doc.documentElement, {
      childList: true, subtree: true, attributes: true, attributeFilter: ["data-view-id"],
    });
    mount();
    return { dispose() { stop(); navigation.disconnect(); cleanupArea?.(); } };
  }
  if (typeof module !== "undefined") module.exports = { settleDiagramView };
  else root.settleDiagramView = settleDiagramView;
})(typeof window === "undefined" ? globalThis : window);
