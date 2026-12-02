﻿﻿﻿// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import type { DOMWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client";
import { askConfirm, askPrompt } from "../services/dialog";
import { useToastStore } from "../stores/toast";
import DocAuditPanel from "./DocAuditPanel.vue";

vi.mock("../services/dialog", () => ({
  askConfirm: vi.fn(),
  askPrompt: vi.fn(),
}));

vi.mock("../api/client", () => ({
  listAuditTasks: vi.fn(),
  getAuditBudget: vi.fn(),
  getAuditTask: vi.fn(),
  getAuditSource: vi.fn(),
  getAuditBaseline: vi.fn(),
  saveAuditBaseline: vi.fn(),
  saveAuditBudget: vi.fn(),
  reviewAuditTask: vi.fn(),
  retryAuditTask: vi.fn(),
  auditReportUrl: vi.fn((id: string, format = "md") => `/api/v1/audit/tasks/${id}/report?format=${format}`),
}));

function makeTask(overrides: Partial<client.AuditTask> = {}): client.AuditTask {
  return {
    audit_id: "aud_1",
    name: "制度.md",
    scope: "admin",
    status: "pending_review",
    stage: "summarizing",
    progress: 100,
    verdict: "unrelated",
    risk_score: 55,
    budget_exceeded: false,
    summary: "与公司制度无关",
    review_hint: "建议归档",
    token_usage: 1200,
    reviewed_by: null,
    review_action: null,
    created_at: "2026-11-30T08:00:00Z",
    finished_at: "2026-11-30T08:01:00Z",
    ...overrides,
  };
}

function makeDetail(overrides: Partial<client.AuditTaskDetail> = {}): client.AuditTaskDetail {
  return {
    ...makeTask(),
    baseline_version: 1,
    dimension_scores: {},
    baseline_checks: [],
    evidence: [],
    queries: [],
    review_comment: null,
    reviewed_at: null,
    review_log: [],
    findings: [
      {
        dimension: "相关性",
        severity: "high",
        quote: "旧原文摘录",
        reason: "与制度无关",
        confidence: 0.9,
        agent: "auditor",
        verified_status: "verified",
        rationale: "—",
      },
    ],
    ...overrides,
  };
}

function mountPanel() {
  setActivePinia(createPinia());
  return mount(DocAuditPanel, { props: { scope: "admin" } });
}

function buttonIn(wrapper: { findAll: (selector: string) => DOMWrapper<Element>[] }, text: string) {
  const button = wrapper.findAll("button").find((item) => item.text() === text);
  if (!button) throw new Error(`没有找到按钮：${text}`);
  return button;
}

describe("DocAuditPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(askConfirm).mockResolvedValue(true);
    vi.mocked(askPrompt).mockResolvedValue("");
    vi.mocked(client.listAuditTasks).mockResolvedValue({ items: [], total: 0 });
    vi.mocked(client.getAuditBudget).mockResolvedValue({
      used_today: 0,
      doc_token_budget: 80000,
      daily_token_budget: 1000000,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("does not review when the comment prompt is cancelled", async () => {
    vi.mocked(client.listAuditTasks).mockResolvedValue({ items: [makeTask()], total: 1 });
    vi.mocked(askConfirm).mockResolvedValue(true);
    vi.mocked(askPrompt).mockResolvedValue(null);
    const wrapper = mountPanel();
    await flushPromises();

    await buttonIn(wrapper, "放行").trigger("click");
    await flushPromises();

    expect(client.reviewAuditTask).not.toHaveBeenCalled();
  });

  it("rejects with the entered comment and clears the stale detail and source", async () => {
    vi.mocked(client.listAuditTasks).mockResolvedValue({
      items: [makeTask({ audit_id: "aud_9", name: "食谱.md" })],
      total: 1,
    });
    vi.mocked(client.getAuditTask).mockResolvedValue(makeDetail({ audit_id: "aud_9", name: "食谱.md" }));
    vi.mocked(client.getAuditSource).mockResolvedValue({
      audit_id: "aud_9",
      name: "食谱.md",
      content: "机密原文",
    });
    vi.mocked(client.reviewAuditTask).mockResolvedValue(
      makeTask({ audit_id: "aud_9", status: "rejected_final" }),
    );
    vi.mocked(askConfirm).mockResolvedValue(true);
    vi.mocked(askPrompt).mockResolvedValue("含无关内容");
    const wrapper = mountPanel();
    await flushPromises();

    await buttonIn(wrapper, "详情").trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("旧原文摘录");

    await buttonIn(wrapper, "查看原文").trigger("click");
    await flushPromises();
    expect(wrapper.get(".source").text()).toContain("机密原文");

    await buttonIn(wrapper, "驳回").trigger("click");
    await flushPromises();

    expect(client.reviewAuditTask).toHaveBeenCalledWith("aud_9", "reject", "含无关内容");
    expect(wrapper.find(".drawer").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("机密原文");
    expect(wrapper.text()).not.toContain("旧原文摘录");
  });

  it("archives with the entered comment", async () => {
    vi.mocked(client.listAuditTasks).mockResolvedValue({ items: [makeTask({ audit_id: "aud_3" })], total: 1 });
    vi.mocked(client.getAuditBaseline).mockResolvedValue({
      version: 1,
      doc_classes: [],
      required_elements: [],
      blacklist_keywords: [],
      blocked_topics: [],
      sensitive_patterns: [],
    });
    vi.mocked(client.reviewAuditTask).mockResolvedValue(
      makeTask({ audit_id: "aud_3", status: "archived" }),
    );
    vi.mocked(askConfirm).mockResolvedValue(true);
    vi.mocked(askPrompt).mockResolvedValue("暂时归档");
    const wrapper = mountPanel();
    await flushPromises();

    await buttonIn(wrapper, "归档").trigger("click");
    await flushPromises();

    expect(client.reviewAuditTask).toHaveBeenCalledWith("aud_3", "archive", "暂时归档");
  });

  it("clears the previously loaded source when switching to another task", async () => {
    vi.mocked(client.listAuditTasks).mockResolvedValue({
      items: [
        makeTask({ audit_id: "aud_1", name: "甲.md" }),
        makeTask({ audit_id: "aud_2", name: "乙.md" }),
      ],
      total: 2,
    });
    vi.mocked(client.getAuditTask)
      .mockResolvedValueOnce(makeDetail({ audit_id: "aud_1", name: "甲.md" }))
      .mockResolvedValueOnce(makeDetail({ audit_id: "aud_2", name: "乙.md", findings: [] }));
    vi.mocked(client.getAuditSource).mockResolvedValue({
      audit_id: "aud_1",
      name: "甲.md",
      content: "甲原文",
    });
    const wrapper = mountPanel();
    await flushPromises();

    const cards = wrapper.findAll(".audit-review .audit-item");
    await buttonIn(cards[0], "详情").trigger("click");
    await flushPromises();
    await buttonIn(wrapper, "查看原文").trigger("click");
    await flushPromises();
    expect(wrapper.get(".source").text()).toContain("甲原文");

    await buttonIn(cards[1], "详情").trigger("click");
    await flushPromises();

    expect(wrapper.find(".source").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("甲原文");
  });

  it("retries a failed task", async () => {
    vi.mocked(client.listAuditTasks).mockResolvedValue({
      items: [makeTask({ audit_id: "aud_5", status: "failed" })],
      total: 1,
    });
    vi.mocked(client.retryAuditTask).mockResolvedValue(makeTask({ audit_id: "aud_5", status: "pending" }));
    const wrapper = mountPanel();
    await flushPromises();

    await buttonIn(wrapper, "重试").trigger("click");
    await flushPromises();

    expect(client.retryAuditTask).toHaveBeenCalledWith("aud_5");
  });

  it("keeps the task list visible when the budget request fails", async () => {
    vi.mocked(client.listAuditTasks).mockResolvedValue({ items: [makeTask()], total: 1 });
    vi.mocked(client.getAuditBudget).mockRejectedValue(new Error("预算服务不可用"));
    const wrapper = mountPanel();
    await flushPromises();

    expect(wrapper.text()).toContain("制度.md");
    expect(wrapper.find(".form-error").exists()).toBe(false);
  });

  it("shows a readable error for invalid baseline JSON", async () => {
    const wrapper = mountPanel();
    await flushPromises();

    await buttonIn(wrapper, "审计基线").trigger("click");
    await flushPromises();
    expect(wrapper.get(".baseline-editor").attributes("aria-label")).toBe("审计基线 JSON");

    await wrapper.get(".baseline-editor").setValue("{ 非法");
    await buttonIn(wrapper, "保存基线").trigger("click");
    await flushPromises();

    expect(client.saveAuditBaseline).not.toHaveBeenCalled();
    const toast = useToastStore();
    expect(toast.items.some((item) => item.message.includes("JSON"))).toBe(true);
  });

  it("shows elapsed time for in-flight tasks", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    vi.setSystemTime(new Date("2026-11-30T08:02:05Z"));
    vi.mocked(client.listAuditTasks).mockResolvedValue({
      items: [
        makeTask({
          status: "analyzing",
          stage: "analyzing",
          progress: 40,
          finished_at: null,
          created_at: "2026-11-30T08:00:00Z",
        }),
      ],
      total: 1,
    });
    const wrapper = mountPanel();
    await flushPromises();

    expect(wrapper.text()).toContain("已用时 2 分 5 秒");
  });

  it("stops polling after unmount", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    vi.mocked(client.listAuditTasks).mockResolvedValue({
      items: [makeTask({ status: "analyzing", finished_at: null })],
      total: 1,
    });
    const wrapper = mountPanel();
    await flushPromises();
    const calls = vi.mocked(client.listAuditTasks).mock.calls.length;

    wrapper.unmount();
    await vi.advanceTimersByTimeAsync(6000);

    expect(client.listAuditTasks).toHaveBeenCalledTimes(calls);
  });
});
