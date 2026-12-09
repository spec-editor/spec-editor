/**
 * @implements CON-088
 */
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CardColumns } from "../DeliveryColumns";

describe("delivery board card title and where-now popup", () => {
  it("card shows title and lane state while keeping the hover popup hidden until hovered", () => {
    const html = renderToStaticMarkup(
      <CardColumns
        columns={[{ id: "dev", title: "Dev", count: 1, cards: [{ id: "REQ-1", title: "Card title", whereNow: "waiting: slot 3" }] }]}
      />,
    );
    expect(html).toContain("Card title");
    expect(html).toContain('data-testid="delivery-lane-state">waiting: slot 3</div>');
    expect(html).not.toContain('data-testid="delivery-where-now"');
  });
});
