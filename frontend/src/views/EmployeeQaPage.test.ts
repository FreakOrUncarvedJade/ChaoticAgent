// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client";
import EmployeeQaPage from "./EmployeeQaPage.vue";

vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>("../api/client");
  return {
    ...actual,
    askEmployeeQuestion: vi.fn(),
    getRagQuota: vi.fn(),
    getRagHistory: vi.fn(),
  };
});

const LONG_ANSWER = "根据《请假制度》第三条规定，" + "员工申请年假需要提前三天在系统中提交。".repeat(10);

const quota = { enabled: true, daily_limit: 20000, used_today: 500, remaining: 19500 };

const history = [
  {
    id: "rag_1",
    question: "年假几天",
    answer: "年假 5 天",
    citations: ["leave.md"],
    prompt_tokens: 100,
    completion_tokens: 20,
    estimated: false,
    created_at: "2026-11-30T02:00:00Z",
  },
];

function mountPage() {
  return mount(EmployeeQaPage);
}

describe("EmployeeQaPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(client.getRagQuota).mockResolvedValue(quota);
    vi.mocked(client.getRagHistory).mockResolvedValue(history);
  });

  it("renders quota and recent history", async () => {
    const wrapper = mountPage();
    await flushPromises();
    expect(wrapper.get('[data-testid="qa-quota"]').text()).toContain("19500");
    expect(wrapper.text()).toContain("年假几天");
    expect(wrapper.text()).toContain("年假 5 天");
  });

  it("limits the question input to 100 chars", async () => {
    const wrapper = mountPage();
    await flushPromises();
    const input = wrapper.get('[data-testid="qa-input"]');
    expect(input.attributes("maxlength")).toBe("100");
    await input.setValue("年假几天");
    expect(wrapper.get('[data-testid="qa-counter"]').text()).toBe("4/100");
  });

  it("shows the full answer and citations without truncation", async () => {
    vi.mocked(client.askEmployeeQuestion).mockResolvedValue({
      answer: LONG_ANSWER,
      citations: ["leave.md"],
      tokens: { prompt_tokens: 120, completion_tokens: 30, total_tokens: 150, estimated: false },
      quota: { ...quota, used_today: 650, remaining: 19350 },
    });
    const wrapper = mountPage();
    await flushPromises();

    await wrapper.get('[data-testid="qa-input"]').setValue("年假几天");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(client.askEmployeeQuestion).toHaveBeenCalledWith("年假几天");
    expect(wrapper.get('[data-testid="qa-answer"]').text()).toContain(LONG_ANSWER);
    expect(wrapper.get('[data-testid="qa-answer"]').text()).toContain("leave.md");
    expect((wrapper.get('[data-testid="qa-input"]').element as HTMLTextAreaElement).value).toBe("");
    expect(wrapper.get('[data-testid="qa-quota"]').text()).toContain("19350");
  });

  it("shows a friendly message when the daily quota is exhausted", async () => {
    vi.mocked(client.askEmployeeQuestion).mockRejectedValue(new client.ApiError(429, "quota"));
    const wrapper = mountPage();
    await flushPromises();

    await wrapper.get('[data-testid="qa-input"]').setValue("年假几天");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(wrapper.get('[data-testid="qa-error"]').text()).toContain("额度已用完");
  });
});