// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client";
import AuditDashboardPage from "./AuditDashboardPage.vue";

vi.mock("../api/client", () => ({ getAuditOverview: vi.fn() }));

const overview = {
  summary: {
    versions: 2,
    reviews: 3,
    approved: 2,
    rejected: 1,
    auto_runs: 1,
    auto_failed: 1,
    published_periods: 1,
  },
  versions: [
    {
      session_id: "ses_1",
      version: 2,
      kind: "schedule",
      actor: "admin",
      created_at: "2026-11-30T08:00:00Z",
    },
  ],
  reviews: [
    {
      session_id: "ses_1",
      gate: "result",
      decision: "approve",
      comment: null,
      actor: "admin",
      created_at: "2026-11-30T09:00:00Z",
    },
  ],
  auto_runs: [
    {
      session_id: "ses_2",
      team_id: "team_x",
      period_start: "2026-12-01",
      days: 7,
      status: "failed",
      message: "no employees",
      created_at: "2026-11-30T10:00:00Z",
    },
  ],
};

describe("AuditDashboardPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(client.getAuditOverview).mockResolvedValue(overview);
  });

  it("renders summary and audit rows", async () => {
    const wrapper = mount(AuditDashboardPage);
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("发布版本");
    expect(text).toContain("ses_1");
    expect(text).toContain("结果审核");
    expect(text).toContain("通过");
    expect(text).toContain("team_x");
    expect(text).toContain("失败");
    expect(text).toContain("no employees");
  });

  it("refreshes the overview on demand", async () => {
    const wrapper = mount(AuditDashboardPage);
    await flushPromises();
    await wrapper.find("button").trigger("click");
    await flushPromises();
    expect(client.getAuditOverview).toHaveBeenCalledTimes(2);
  });

  it("shows an error when the overview fails to load", async () => {
    vi.mocked(client.getAuditOverview).mockRejectedValue(new Error("请求失败 403"));
    const wrapper = mount(AuditDashboardPage);
    await flushPromises();
    expect(wrapper.text()).toContain("请求失败 403");
  });
});