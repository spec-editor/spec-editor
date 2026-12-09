// @vitest-environment jsdom
/**
 * @implements COM-510
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it } from "vitest";
import { NoObservationsState } from "../ui";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("NoObservationsState", () => {
  it("shows the reason for the window, not a spinner", async () => {
    const container = document.createElement("div");
    await act(async () => {
      createRoot(container).render(<NoObservationsState window="7d" />);
    });
    expect(container.textContent).toContain("No observations for the “7d” window.");
    expect(container.querySelector(".spinner")).toBeNull();
  });
});
