// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client";
import { askConfirm, askPrompt } from "../services/dialog";
import KbPage from "./KbPage.vue";

vi.mock("../services/dialog", () => ({
  askConfirm: vi.fn(),
  askPrompt: vi.fn(),
}));

vi.mock("../api/client", () => ({
  listKbDocuments: vi.fn(),
  uploadKbDocument: vi.fn(),
  deleteKbDocument: vi.fn(),
  reindexKb: vi.fn(),
  listAuditTasks: vi.fn(),
  getAuditBudget: vi.fn(),
  getAuditTask: vi.fn(),
  getAuditSource: vi.fn(),
  getAuditBaseline: vi.fn(),
  saveAuditBaseline: vi.fn(),
  saveAuditBudget: vi.fn(),
  reviewAuditTask: vi.fn(),
  retryAuditTask: vi.fn(),
  auditReportUrl: vi.fn(),
}));

const listing = {
  documents: [
    {
      name: "complaint.md",
      size_bytes: 2048,
      modified_at: "2026-11-30T08:00:00Z",
      chunks: 3,
      indexed: true,
    },
  ],
  corpus_version: "abc12345",
  semantic_available: true,
  rerank_available: false,
  chunks: 3,
};

const rebuilt = {
  name: "new.md",
  chunks: 4,
  corpus_version: "new12345",
  semantic_available: true,
  rerank_available: false,
};

function mountPage() {
  setActivePinia(createPinia());
  return mount(KbPage);
}

describe("KbPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(askConfirm).mockResolvedValue(true);
    vi.mocked(askPrompt).mockResolvedValue("");
    vi.mocked(client.listKbDocuments).mockResolvedValue(listing);
    vi.mocked(client.listAuditTasks).mockResolvedValue({ items: [], total: 0 });
    vi.mocked(client.getAuditBudget).mockResolvedValue({
      used_today: 0,
      doc_token_budget: 80000,
      daily_token_budget: 1000000,
    });
  });

  it("renders status and document rows", async () => {
    const wrapper = mountPage();
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("abc12345");
    expect(text).toContain("complaint.md");
    expect(text).toContain("已索引");
    expect(text).toContain("2.0 KB");
  });

  it("submits an upload for audit and clears the selection", async () => {
    vi.mocked(client.uploadKbDocument).mockResolvedValue({ audit_id: "aud_1", status: "pending" });
    const wrapper = mountPage();
    await flushPromises();

    const input = wrapper.find('input[type="file"]');
    Object.defineProperty(input.element, "files", {
      configurable: true,
      value: [{ name: "new.md", text: () => Promise.resolve("# 新制度\n\n## 一\n\n内容") }],
    });
    await input.trigger("change");
    await flushPromises();
    await wrapper.find("form").trigger("submit");
    await flushPromises();

    expect(client.uploadKbDocument).toHaveBeenCalledWith({
      name: "new.md",
      content: "# 新制度\n\n## 一\n\n内容",
    });
    // 审计通过后才会入库，上传本身不再刷新语料列表。
    expect(client.listKbDocuments).toHaveBeenCalledTimes(1);
  });

  it("renders pending review tasks and allows an audited document", async () => {
    vi.mocked(client.listAuditTasks).mockResolvedValue({
      items: [
        {
          audit_id: "aud_9",
          name: "食谱.md",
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
        },
      ],
      total: 1,
    });
    vi.mocked(askConfirm).mockResolvedValue(true);
    vi.mocked(askPrompt).mockResolvedValue("确认可用");
    vi.mocked(client.reviewAuditTask).mockResolvedValue({
      ...(await client.listAuditTasks()).items[0],
      status: "ingested",
    });
    const wrapper = mountPage();
    await flushPromises();

    expect(wrapper.text()).toContain("食谱.md");
    expect(wrapper.text()).toContain("无关内容");

    const allow = wrapper.findAll(".audit-review .btn-primary")[0];
    await allow.trigger("click");
    await flushPromises();
    expect(client.reviewAuditTask).toHaveBeenCalledWith("aud_9", "allow", "确认可用");
  });

  it("opens and saves the audit baseline", async () => {
    const baseline = {
      version: 1,
      doc_classes: ["考勤管理"],
      required_elements: ["发布部门"],
      blacklist_keywords: [],
      blocked_topics: [],
      sensitive_patterns: [],
    };
    vi.mocked(client.getAuditBaseline).mockResolvedValue(baseline);
    vi.mocked(client.saveAuditBaseline).mockResolvedValue({ ...baseline, version: 2 });
    const wrapper = mountPage();
    await flushPromises();

    const toggle = wrapper.findAll("button").find((btn) => btn.text().includes("审计基线"));
    expect(toggle).toBeTruthy();
    await toggle!.trigger("click");
    await flushPromises();
    expect(client.getAuditBaseline).toHaveBeenCalled();

    await wrapper.get(".baseline-editor").setValue(JSON.stringify({ ...baseline, doc_classes: ["考勤管理", "薪酬管理"] }));
    const save = wrapper.findAll("button").find((btn) => btn.text().includes("保存基线"));
    await save!.trigger("click");
    await flushPromises();
    expect(client.saveAuditBaseline).toHaveBeenCalledWith({
      ...baseline,
      doc_classes: ["考勤管理", "薪酬管理"],
    });
  });

  it("deletes a document after confirmation", async () => {
    vi.mocked(askConfirm).mockResolvedValue(true);
    vi.mocked(client.deleteKbDocument).mockResolvedValue(rebuilt);
    const wrapper = mountPage();
    await flushPromises();

    await wrapper.find("tbody .btn-danger").trigger("click");
    await flushPromises();

    expect(client.deleteKbDocument).toHaveBeenCalledWith("complaint.md");
    expect(client.listKbDocuments).toHaveBeenCalledTimes(2);
  });

  it("shows the upstream error when the knowledge base is unavailable", async () => {
    vi.mocked(client.listKbDocuments).mockRejectedValue(new Error("知识库未配置"));
    const wrapper = mountPage();
    await flushPromises();
    expect(wrapper.text()).toContain("知识库未配置");
  });
});