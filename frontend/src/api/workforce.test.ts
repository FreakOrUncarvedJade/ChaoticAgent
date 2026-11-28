import { afterEach, describe, expect, it, vi } from "vitest";

import {
  WorkforceApiError,
  cancelSwapRequest,
  decideLeaveRequest,
  decideSwapRequest,
  decideSwapTarget,
  downloadPublicationCsv,
  fillGap,
  getGapCandidates,
  getOperationsSummary,
  getPublication,
  getPublicationAnalytics,
  getPublicationGaps,
  humanizeWorkforceError,
  listLeaveRequests,
  listSwapRequests,
  listTeammates,
  markNotificationRead,
  myCalendarUrl,
  myLeaveRequests,
  mySwapRequests,
  resetCalendarToken,
  respondConfirmation,
  sendReminders,
  submitLeaveRequest,
  submitSwapRequest,
} from "./workforce";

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

describe("workforce operations endpoints", () => {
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

  it("loads the operations summary", async () => {
    const fetchMock = stub({ items: [] });
    await getOperationsSummary();
    expect(fetchMock.mock.calls[0][0]).toBe("/workforce-api/operations/summary");
  });

  it("sends reminders with explicit ids", async () => {
    const fetchMock = stub({ reminded: 1, skipped_no_account: 0, message: "x" });
    await sendReminders("pub_1", ["emp_1"]);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/publications/pub_1/reminders");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ employee_ids: ["emp_1"] });
  });

  it("maps reminder failure codes to Chinese hints", () => {
    expect(humanizeWorkforceError("publication_superseded")).toBe("该版本已被替换，无法提醒");
    expect(humanizeWorkforceError("forbidden")).toBe("无权进行该操作");
  });

  it("surfaces a superseded reminder failure from the request layer", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "publication_superseded" }), {
            status: 409,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );

    await expect(sendReminders("pub_1")).rejects.toThrow("该版本已被替换，无法提醒");
  });
});

describe("publication CSV export", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("downloads the CSV blob through the request layer", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response("\ufeff员工工号,员工姓名\r\n", {
          status: 200,
          headers: { "Content-Type": "text/csv; charset=utf-8" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const blob = await downloadPublicationCsv("pub_1");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/publications/pub_1/export.csv");
    expect(init?.credentials).toBe("include");
    expect(blob).toBeInstanceOf(Blob);
    expect(await blob.text()).toContain("员工工号");
  });

  it("surfaces a Chinese error instead of saving the error body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "not_found" }), {
            status: 404,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );

    await expect(downloadPublicationCsv("pub_1")).rejects.toThrow("资源不存在或无权访问");
  });
});

describe("publication analytics", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("loads analytics for a publication", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ publication: { id: "pub_1" } }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getPublicationAnalytics("pub_1");

    expect(fetchMock.mock.calls[0][0]).toBe("/workforce-api/publications/pub_1/analytics");
  });

  it("maps the invalid shift time failure to a Chinese hint", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "invalid_shift_time" }), {
            status: 500,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );

    await expect(getPublicationAnalytics("pub_1")).rejects.toThrow(
      "班次时间数据异常，请检查该版本排班",
    );
  });
});

describe("leave requests", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("submits a leave request", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ id: "lv_1", status: "pending" }), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await submitLeaveRequest({
      start_date: "2026-12-01",
      end_date: "2026-12-02",
      reason: "家中有事",
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/me/leave-requests");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      start_date: "2026-12-01",
      end_date: "2026-12-02",
      reason: "家中有事",
    });
  });

  it("loads my leave requests", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await myLeaveRequests();

    expect(fetchMock.mock.calls[0][0]).toBe("/workforce-api/me/leave-requests");
  });

  it("lists team requests with an optional status filter", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await listLeaveRequests("team_1", "pending");

    expect(fetchMock.mock.calls[0][0]).toBe(
      "/workforce-api/leave-requests?team_id=team_1&status=pending",
    );
  });

  it("posts a decision", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ id: "lv_1", status: "approved", revisions: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await decideLeaveRequest("lv_1", "approve");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/leave-requests/lv_1/decision");
    expect(JSON.parse(String(init?.body))).toEqual({ action: "approve", note: "" });
  });

  it("maps overlap and expired failures to Chinese hints", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "leave_overlap" }), {
            status: 409,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );
    await expect(myLeaveRequests()).rejects.toThrow("该时间段已有未结束的请假申请");

    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "leave_expired" }), {
            status: 409,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );
    await expect(myLeaveRequests()).rejects.toThrow("请假日期已过去，无法批准");
  });
});

describe("swap requests", () => {
  afterEach(() => vi.unstubAllGlobals());

  function stub(payload: unknown, status = 200) {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify(payload), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("loads teammates with their shifts", async () => {
    const fetchMock = stub({ publication_id: "pub_1", items: [] });
    await listTeammates();
    expect(fetchMock.mock.calls[0][0]).toBe("/workforce-api/me/teammates");
  });

  it("submits a swap request", async () => {
    const fetchMock = stub({ id: "sw_1", status: "pending_target" }, 201);
    await submitSwapRequest({
      publication_id: "pub_1",
      kind: "swap",
      target_employee_id: "emp_2",
      date: "2026-12-10",
      shift_id: "morning",
      target_date: "2026-12-12",
      target_shift_id: "evening",
      reason: "那天有事",
    });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/me/swap-requests");
    expect(JSON.parse(String(init?.body))).toEqual({
      publication_id: "pub_1",
      kind: "swap",
      target_employee_id: "emp_2",
      date: "2026-12-10",
      shift_id: "morning",
      target_date: "2026-12-12",
      target_shift_id: "evening",
      reason: "那天有事",
    });
  });

  it("loads my requests and posts target/cancel/manager decisions", async () => {
    const fetchMock = stub({ items: [] });
    await mySwapRequests();
    await decideSwapTarget("sw_1", "accept", "可以");
    await cancelSwapRequest("sw_1");
    await listSwapRequests("team_1", "pending_manager");
    await decideSwapRequest("sw_1", "approve");

    const urls = fetchMock.mock.calls.map((call) => call[0]);
    expect(urls).toEqual([
      "/workforce-api/me/swap-requests",
      "/workforce-api/swap-requests/sw_1/target-decision",
      "/workforce-api/me/swap-requests/sw_1/cancel",
      "/workforce-api/swap-requests?team_id=team_1&status=pending_manager",
      "/workforce-api/swap-requests/sw_1/decision",
    ]);
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      action: "accept",
      note: "可以",
    });
    expect(fetchMock.mock.calls[2][1]?.method).toBe("POST");
  });

  it("carries rule violations on the thrown error", async () => {
    stub(
      {
        detail: {
          code: "swap_rule_violation",
          violations: [{ code: "skill_mismatch", message: "缺少技能：收银" }],
        },
      },
      422,
    );

    await expect(
      submitSwapRequest({
        publication_id: "pub_1",
        kind: "swap",
        target_employee_id: "emp_2",
        date: "2026-12-10",
        shift_id: "morning",
      }),
    ).rejects.toMatchObject({
      message: "换班不符合规则，请查看具体原因",
      violations: [{ code: "skill_mismatch", message: "缺少技能：收银" }],
    });

    const error = await submitSwapRequest({
      publication_id: "pub_1",
      kind: "swap",
      target_employee_id: "emp_2",
      date: "2026-12-10",
      shift_id: "morning",
    }).catch((e) => e);
    expect(error).toBeInstanceOf(WorkforceApiError);
  });
});

describe("gap endpoints", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("loads gaps and candidates", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getPublicationGaps("pub_1");
    await getGapCandidates("pub_1", "2026-12-10", "morning");

    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
      "/workforce-api/publications/pub_1/gaps",
      "/workforce-api/publications/pub_1/gaps/candidates?date=2026-12-10&shift_id=morning",
    ]);
  });

  it("posts a fill request", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(
          JSON.stringify({
            publication_id: "pub_2",
            version: 4,
            date: "2026-12-10",
            shift_id: "morning",
            employee_id: "emp_1",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await fillGap("pub_1", {
      date: "2026-12-10",
      shift_id: "morning",
      employee_id: "emp_1",
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/publications/pub_1/gaps/fill");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      date: "2026-12-10",
      shift_id: "morning",
      employee_id: "emp_1",
    });
  });
});

describe("workforce calendar endpoints", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("loads and resets the calendar URL", async () => {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ url: "/workforce-api/calendar/t.ics" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    await myCalendarUrl();
    await resetCalendarToken("emp_1");
    expect(fetchMock.mock.calls[0][0]).toBe("/workforce-api/me/calendar");
    expect(fetchMock.mock.calls[1][0]).toBe("/workforce-api/employees/emp_1/calendar-token/reset");
    expect(fetchMock.mock.calls[1][1]?.method).toBe("POST");
    vi.unstubAllGlobals();
  });
});
