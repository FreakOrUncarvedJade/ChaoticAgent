import { afterEach, describe, expect, it, vi } from "vitest";

import { getPublication, markNotificationRead, respondConfirmation } from "./workforce";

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

describe("workforce manager endpoints", () => {
  afterEach(() => vi.unstubAllGlobals());

  function stub(payload: unknown) {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("loads a publication detail by id", async () => {
    const fetchMock = stub({ id: "pub_1", assignments: [], confirmations: [] });

    await getPublication("pub_1");

    expect(fetchMock.mock.calls[0][0]).toBe("/workforce-api/publications/pub_1");
  });

  it("marks a notification as read", async () => {
    const fetchMock = stub({ id: "ntf_1", read: true });

    await markNotificationRead("ntf_1");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/notifications/ntf_1/read");
    expect(init?.method).toBe("POST");
  });
});
