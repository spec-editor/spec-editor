// @implements WID-031
// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import { init } from "../src/sdk.ts";

function setup() {
  document.body.innerHTML = `<section data-spec-id="WID-031"><p><span id="leaf">x</span></p></section>`;
  const fetchMock = vi.fn(async () => new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
  const sdk = init({ endpoint: "http://x.test", token: "t", app: "a" });
  fetchMock.mockClear();
  const host = document.getElementById("spec-editor-sdk-host")!;
  const outline = () => Array.from(host.shadowRoot!.querySelectorAll<HTMLElement>("*"))
    .filter((e) => e.style.display === "block");
  const hover = () =>
    document.getElementById("leaf")!.dispatchEvent(new MouseEvent("mousemove", { bubbles: true, composed: true }));
  return { sdk, fetchMock, outline, hover };
}

describe("capture mode", () => {
  it("capture mode outlines the nearest data-spec-id ancestor and shows its id", () => {
    const { sdk, outline, hover } = setup();
    sdk.start();
    hover();
    expect(outline().some((e) => e.textContent === "WID-031")).toBe(true);
    sdk.destroy();
  });

  it("capture mode exits on Esc without posting a frame", () => {
    const { sdk, fetchMock, outline, hover } = setup();
    sdk.start();
    hover();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(outline()).toHaveLength(0);
    hover();
    expect(outline()).toHaveLength(0);
    expect(fetchMock).not.toHaveBeenCalled();
    sdk.destroy();
  });

  it("capture mode exits on a second start() without posting a frame", () => {
    const { sdk, fetchMock, outline, hover } = setup();
    sdk.start();
    sdk.start();
    hover();
    expect(outline()).toHaveLength(0);
    expect(fetchMock).not.toHaveBeenCalled();
    sdk.destroy();
  });
});
