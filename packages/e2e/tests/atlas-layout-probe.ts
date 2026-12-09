import type { Page } from "@playwright/test";

/** Measure rendered rows, including plain breadcrumb/title text and nested scroll containers. */
export async function atlasLayoutProbe(page: Page) {
  return page.evaluate(() => {
    const canvas = document.querySelector('[data-testid="canvas"]')!;
    const toolbar = document.querySelector(".slim-toolbar")!;
    const workspace = document.querySelector('[aria-label="Knowledge canvas"]')!;
    const top = canvas.getBoundingClientRect().top;
    const start = toolbar.getBoundingClientRect().top;
    const controls = "button, input, select, [role=button]";
    const visible = (el: Element) => {
      const r = el.getBoundingClientRect();
      const style = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && style.visibility === "visible" && style.display !== "none";
    };
    const label = (el: Element) => (el.getAttribute("aria-label") || el.getAttribute("placeholder") ||
      el.getAttribute("title") || el.textContent || "").replace(/\s+/g, " ").trim();
    const elements = [...new Set([
      ...toolbar.querySelectorAll(controls),
      ...workspace.querySelectorAll(`${controls}, .breadcrumbs > :not(button), .scope-label, .canvas-header h1`),
    ])].filter(el => {
      const r = el.getBoundingClientRect();
      return visible(el) && r.top >= start && r.top < top;
    }).sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
    const rows: { y: number; bottom: number; labels: string[] }[] = [];
    const labels: string[] = [];
    const clippedControls: string[] = [];
    const occludedControls: string[] = [];
    const scrollContainers = new Set<Element>([document.documentElement, document.body, toolbar, workspace]);
    for (const el of elements) {
      const r = el.getBoundingClientRect();
      const center = (r.top + r.bottom) / 2;
      const row = rows.find(row => center >= row.y && center <= row.bottom);
      const name = label(el);
      if (row) {
        row.y = Math.min(row.y, r.top);
        row.bottom = Math.max(row.bottom, r.bottom);
        row.labels.push(name);
      } else rows.push({ y: r.top, bottom: r.bottom, labels: [name] });
      // Separators are decoration; repeated breadcrumb/title text is a duplicate.
      if (name && name !== "/") labels.push(name);
      // An outer container can fit while an inner flex row scrolls horizontally.
      for (let ancestor = el.parentElement; ancestor; ancestor = ancestor.parentElement) scrollContainers.add(ancestor);
      if (el.matches(controls)) {
        let clipped = r.left < -1 || r.right > innerWidth + 1 || r.top < start - 1 || r.bottom > top + 1;
        for (let ancestor = el.parentElement; ancestor; ancestor = ancestor.parentElement) {
          const style = getComputedStyle(ancestor);
          const bounds = ancestor.getBoundingClientRect();
          if (/(auto|scroll|hidden|clip)/.test(style.overflowX) && (r.left < bounds.left - 1 || r.right > bounds.right + 1)) clipped = true;
          if (/(auto|scroll|hidden|clip)/.test(style.overflowY) && (r.top < bounds.top - 1 || r.bottom > bounds.bottom + 1)) clipped = true;
        }
        if (clipped) clippedControls.push(name);
        const hit = document.elementFromPoint(r.left + r.width / 2, center);
        if (!hit || !(hit === el || el.contains(hit))) occludedControls.push(name);
      }
    }
    // CON-149's question line under the tabs is view text, not a control row
    // (REQ-176 budgets the control rows), so its height is not counted.
    const question = document.querySelector(".view-question-host")?.getBoundingClientRect();
    const questionHeight = question && question.top >= start && question.bottom <= top + 1 ? question.height : 0;
    return {
      rows,
      height: top - start - questionHeight,
      clippedControls,
      occludedControls,
      duplicates: [...new Set(labels.filter((name, i) => labels.indexOf(name) !== i))],
      // Disabled Back is still duplicated chrome. Count SVG/icon-only buttons by name too.
      backArrows: [...workspace.querySelectorAll('.breadcrumbs button, [data-testid="atlas-breadcrumb-back"]')]
        .filter(visible).filter(el => /\bback\b/i.test(label(el)) || /[←‹]/.test(el.textContent ?? "")).length,
      horizontalOverflow: [...scrollContainers].filter(el => el.scrollWidth > el.clientWidth + 1)
        .map(el => ({ element: el.id || el.className || el.tagName, clientWidth: el.clientWidth, scrollWidth: el.scrollWidth })),
    };
  });
}
