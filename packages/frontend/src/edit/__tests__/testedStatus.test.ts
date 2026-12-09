/** @implements COM-2397 */
import { expect, it } from "vitest";
import { ELEMENT_STATUSES } from "../types";
import { STATUS_COLORS } from "../../styles/theme";
import {
  parseTreeFilterStateFromSearch,
} from "../../components/sidebar/treeFilterUrl";

it("offers tested between reviewed and confirmed with its own colour and filter", () => {
  expect(ELEMENT_STATUSES.indexOf("tested")).toBe(ELEMENT_STATUSES.indexOf("reviewed") + 1);
  expect(ELEMENT_STATUSES.indexOf("confirmed")).toBe(ELEMENT_STATUSES.indexOf("tested") + 1);
  expect(STATUS_COLORS.tested).toBeTruthy();
  expect(STATUS_COLORS.tested).not.toBe(STATUS_COLORS.confirmed);
  expect(parseTreeFilterStateFromSearch("?status=tested").status).toBe("tested");
});
