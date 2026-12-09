import { describe, expect, it } from "vitest";
import { parseTranscript } from "../transcriptParser";

describe("transcript parser", () => {
  it("orders rows by timestamp, tool calls before the response, and keeps truncation markers", () => {
    const rows = parseTranscript([
      { ts: "2026-01-01T10:00:05Z", response: "second" },
      {
        ts: "2026-01-01T10:00:01Z",
        tool_calls: [{ name: "read_element", purpose: "look", result: "ok" }],
        response: "first",
        truncated: true,
        original_length: { response: 300000 },
      },
    ]);
    expect(rows.map((r) => r.text)).toEqual(["read_element · look · ok", "first", "second"]);
    expect(rows.map((r) => r.ts)).toEqual([
      "2026-01-01T10:00:01Z",
      "2026-01-01T10:00:01Z",
      "2026-01-01T10:00:05Z",
    ]);
    expect(rows[1].truncation).toEqual({ field: "response", originalBytes: 300000 });
    expect(rows[2].truncation).toBeNull();
  });
});
