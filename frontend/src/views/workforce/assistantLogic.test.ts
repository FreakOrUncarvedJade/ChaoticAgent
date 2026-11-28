import { describe, expect, it } from "vitest";
import { formatCitation, trimMessages, uncitedHits } from "./assistantLogic";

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
});
