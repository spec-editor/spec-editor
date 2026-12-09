// @vitest-environment jsdom
/**
 * @implements WID-108
 *
 * Project ticker: logo before the name, no image without a logo,
 * and nothing interactive (no button, link or tabindex).
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { ProjectTicker } from "../ProjectTicker";

function render(props: { name: string; logo?: string }): HTMLElement {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div");
  document.body.appendChild(host);
  act(() => {
    createRoot(host).render(<ProjectTicker {...props} />);
  });
  return host;
}

describe("project ticker name and logo (WID-108)", () => {
  it("renders the logo before the name", () => {
    const host = render({ name: "Acme", logo: "/logo.png" });
    const img = host.querySelector("img");
    const name = host.querySelector(".project-ticker-name");
    expect(img).not.toBeNull();
    expect(name?.textContent).toBe("Acme");
    expect(img!.compareDocumentPosition(name!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("renders no image without a logo", () => {
    const host = render({ name: "Acme" });
    expect(host.querySelector("img")).toBeNull();
    expect(host.textContent).toBe("Acme");
  });

  it("is not interactive", () => {
    const host = render({ name: "Acme", logo: "/logo.png" });
    expect(host.querySelector("button, a, [role=button], [role=link], [tabindex]")).toBeNull();
  });

  it("project ticker absent without project name", () => {
    const page = readFileSync("src/pages/index.tsx", "utf8");
    expect(page).toContain("{ticker?.name && <ProjectTicker");
    expect(page).not.toMatch(/project_name\s*\?\?\s*method\.name/);
  });
});
