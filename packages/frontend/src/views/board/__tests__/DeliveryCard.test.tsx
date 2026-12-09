/**
 * @implements CON-088
 * @implements WID-143
 */
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CardColumns, formatWhen, whenTitle } from "../DeliveryColumns";

const ISO = "2026-10-12T00:13:00Z";
const NOW = Date.parse(ISO) + 37 * 60000;

describe("delivery plain card @implements WID-143", () => {
  const html = renderToStaticMarkup(
    <CardColumns
      columns={[{ id: "dev", title: "Dev", count: 1, cards: [{ id: "REQ-1", title: "Auth", whereNow: "coding", waiting: "waiting on DEP-1" }] }]}
    />,
  );
  const head = html.match(/<header[^>]*>.*?<\/header>/)![0];
  const body = html.replace(head, "");

  it("shows id and title in the header and lane state plus waiting badge in the body", () => {
    expect(head).toContain("REQ-1");
    expect(head).toContain("Auth");
    expect(body).toContain('data-testid="delivery-lane-state">coding</div>');
    expect(body).toContain('data-testid="delivery-waiting-badge">waiting on DEP-1</span>');
  });

  it("keeps the card free of status badges and extra clutter", () => {
    expect(html).not.toContain("delivery-status-badge");
  });
});

describe("delivery card timestamp formatting", () => {
  it("formats ISO text with formatWhen and hides raw ISO", () => {
    const formatted = formatWhen(ISO);
    expect(formatted).toMatch(/^\d{2}\.\d{2} \d{2}:\d{2}$/);
    expect(formatted).not.toMatch(/\d{4}-\d{2}-\d{2}T/);
  });

  it("whenTitle holds the ISO value and relative age", () => {
    expect(whenTitle(ISO, NOW)).toBe(`${ISO} (37 min ago)`);
  });
});
