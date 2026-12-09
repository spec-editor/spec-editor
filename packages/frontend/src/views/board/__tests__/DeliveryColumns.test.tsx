/**
 * @implements CON-088
 * @implements WID-143 — delivery cards show the element id, title and lane state.
 */
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CardColumns } from "../DeliveryColumns";
import { formatStageTime, stageLabel } from "../DeliveryBoard";

function renderCard(title?: string) {
  return renderToStaticMarkup(
    <CardColumns
      columns={[
        {
          id: "dev",
          title: "Dev",
          count: 1,
          cards: [{ id: "REQ-1", title, whereNow: "coding now" }],
        },
      ]}
    />,
  );
}

describe("delivery card content", () => {
  it("shows the element ticker and title in the header and lane state in the body", () => {
    const html = renderCard("Login form");
    const head = html.match(/<header[^>]*>.*?<\/header>/)![0];
    expect(head).toContain('data-testid="element-link"');
    expect(head).toContain(">REQ-1<");
    expect(head).toContain("Login form");
    expect(head).not.toContain("coding now");
    expect(html).toContain('data-testid="delivery-lane-state">coding now</div>');
    expect(html).not.toContain('data-testid="delivery-where-now"');
  });

  it("renders cards without a title", () => {
    const html = renderCard();
    expect(html).toContain(">REQ-1<");
    expect(html).not.toContain('class="card-title"');
    expect(html).toContain("coding now");
  });

  /** @implements REQ-403 */
  it("never clips the card", () => {
    const card = renderCard("Login form").match(/<article[^>]*>/)![0];
    expect(card).not.toContain("max-height");
    expect(card).not.toContain("overflow:hidden");
  });

  /** @implements WID-084.render_delivery_board */
  it("renders flow stage and time in stage when provided", () => {
    const html = renderToStaticMarkup(
      <CardColumns
        columns={[
          {
            id: "coding",
            title: "Coding",
            count: 1,
            cards: [
              {
                id: "MOD-1",
                title: "Payment module",
                whereNow: "Running",
                stage: stageLabel("waiting_for_verification"),
                timeInStage: formatStageTime(500),
              },
            ],
          },
        ]}
      />,
    );
    expect(html).toContain('data-testid="delivery-stage">Waiting for verification</span>');
    expect(html).toContain('data-testid="delivery-time-in-stage">8 min 20 s</span>');
  });

  /** @implements WID-084 */
  it("renders source ticker, last event and card menu actions when provided", () => {
    const html = renderToStaticMarkup(
      <CardColumns
        columns={[
          {
            id: "coding",
            title: "Coding",
            count: 1,
            cards: [
              {
                id: "MOD-1",
                source: "SRC-BUG-1",
                title: "Payment module",
                whereNow: "Running",
                lastEvent: "task/started",
                actions: <button type="button" data-testid="delivery-action-replan">Re-plan</button>,
              },
            ],
          },
        ]}
      />,
    );
    expect(html).toContain(">MOD-1<");
    expect(html).toContain(">SRC-BUG-1<");
    expect(html).toContain('data-testid="delivery-last-event">task/started</span>');
    expect(html).toContain('class="card-menu"');
    expect(html).toContain('data-testid="delivery-action-replan">Re-plan</button>');
  });
});
