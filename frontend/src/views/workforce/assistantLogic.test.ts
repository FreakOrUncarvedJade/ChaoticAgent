import { describe, expect, it } from "vitest";
import { formatCitation, localDateToday, trimMessages, uncitedHits } from "./assistantLogic";

describe("assistantLogic", () => {
  it("keeps the last 20 messages", () => {
    const messages = Array.from({ length: 25 }, (_, i) => ({ role: "user" as const, content: String(i) }));
    expect(trimMessages(messages)).toHaveLength(20);
    expect(trimMessages(messages)[0].content).toBe("5");
  });

  it("formats a citation with heading and source", () => {
    expect(
      formatCitation({ chunk_id: "a", content: "x", source: "complaint.md", heading: "受理", score: 0.9 }),
    ).toBe("受理（complaint.md）");
  });

  it("lists hits that were not cited", () => {
    const hits = [
      { chunk_id: "a", content: "x", source: "s.md", heading: "A", score: 1 },
      { chunk_id: "b", content: "y", source: "s.md", heading: "B", score: 1 },
    ];
    expect(uncitedHits(hits, ["a"]).map((hit) => hit.chunk_id)).toEqual(["b"]);
  });

  it("formats the local calendar day with zero padding", () => {
    expect(localDateToday(new Date(2026, 0, 5, 0, 1))).toBe("2026-01-05");
    expect(localDateToday(new Date(2026, 10, 28, 23, 59))).toBe("2026-11-28");
  });

  it("uses the local day instead of the UTC day for a fixed instant", () => {
    const instant = new Date("2026-11-27T17:00:00Z");
    const localDay = [
      instant.getFullYear(),
      String(instant.getMonth() + 1).padStart(2, "0"),
      String(instant.getDate()).padStart(2, "0"),
    ].join("-");
    expect(localDateToday(instant)).toBe(localDay);
    if (instant.getTimezoneOffset() !== 0) {
      expect(localDateToday(instant)).not.toBe(instant.toISOString().slice(0, 10));
    }
  });
});
