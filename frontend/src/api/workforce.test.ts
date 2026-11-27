import { afterEach, describe, expect, it, vi } from "vitest";

import { respondConfirmation } from "./workforce";

describe("respondConfirmation", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("posts the action and reason to the confirmation endpoint", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ status: "declined" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await respondConfirmation("pub_1", "decline", "时间冲突");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/publications/pub_1/confirmations");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      action: "decline",
      reason: "时间冲突",
    });
  });
});
