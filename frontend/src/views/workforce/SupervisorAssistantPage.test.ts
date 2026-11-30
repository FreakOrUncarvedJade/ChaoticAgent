// @vitest-environment jsdom
import { flushPromises, mount, type DOMWrapper, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("../../api/workforce", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/workforce")>();
  return {
    ...actual,
    listTeams: vi.fn(async () => ({ items: [] })),
    assistantChat: vi.fn(async () => ({ reply: "ok", tool_calls: [], citations: [], citations_valid: true, model: "m", prompt_version: "v", degraded: false })),
    assistantBrief: vi.fn(),
    assistantHandover: vi.fn(),
  };
});

import * as api from "../../api/workforce";
import type { BriefResponse, HandoverResponse, Team } from "../../api/workforce";
import { localDateToday } from "./assistantLogic";
import SupervisorAssistantPage from "./SupervisorAssistantPage.vue";

function team(id = "t1", name = "客服一组"): Team {
  return {
    id,
    name,
    description: "",
    timezone: "Asia/Shanghai",
    active: true,
    managers: [],
    employee_count: 8,
    auto_schedule_enabled: false,
    schedule_lead_days: 3,
  };
}

function briefResponse(degraded = false, citationsValid = true): BriefResponse {
  return {
    facts: { pending: 2 },
    narrative: { title: "今日简报", summary: "摘要", highlights: [], risks: [], actions: [], citation_ids: [] },
    degraded,
    citations_valid: citationsValid,
  };
}

function handoverResponse(citationsValid = true): HandoverResponse {
  return {
    content: { summary: "交接摘要", key_events: [], pending_items: [], next_shift_notes: [], checklist: [] },
    facts: {},
    degraded: false,
    citations_valid: citationsValid,
  };
}

async function mountPage(): Promise<VueWrapper> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/workforce/assistant", component: SupervisorAssistantPage }],
  });
  await router.push("/workforce/assistant");
  const wrapper = mount(SupervisorAssistantPage, { global: { plugins: [router] } });
  await flushPromises();
  return wrapper;
}

function tabButton(wrapper: VueWrapper, label: string): DOMWrapper<Element> {
  const button = wrapper.findAll(".tabs button").find((item) => item.text() === label);
  if (!button) throw new Error(`tab not found: ${label}`);
  return button as DOMWrapper<Element>;
}

function cardButton(wrapper: VueWrapper, card: string, label: string): DOMWrapper<Element> {
  const button = wrapper.findAll(`${card} button`).find((item) => item.text() === label);
  if (!button) throw new Error(`button not found: ${label}`);
  return button as DOMWrapper<Element>;
}

describe("SupervisorAssistantPage", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(api.listTeams).mockReset().mockResolvedValue({ items: [] });
    vi.mocked(api.assistantChat)
      .mockReset()
      .mockResolvedValue({ reply: "ok", tool_calls: [], citations: [], citations_valid: true, model: "m", prompt_version: "v", degraded: false });
    vi.mocked(api.assistantBrief).mockReset().mockResolvedValue(briefResponse());
    vi.mocked(api.assistantHandover).mockReset().mockResolvedValue(handoverResponse());
  });

  it("prompts for a team before sending", async () => {
    const wrapper = await mountPage();
    await wrapper.find("textarea").setValue("今天有什么要处理的？");
    await wrapper.find("form").trigger("submit");
    expect(wrapper.text()).toContain("请先选择团队");
    expect(api.assistantChat).not.toHaveBeenCalled();
  });

  it("keeps the handover draft when switching tabs", async () => {
    const wrapper = await mountPage();
    await tabButton(wrapper, "交接班").trigger("click");
    await wrapper.find(".handover-card textarea").setValue("夜班：3 号机故障待跟进");
    await tabButton(wrapper, "对话").trigger("click");
    await tabButton(wrapper, "交接班").trigger("click");
    const textarea = wrapper.find(".handover-card textarea").element as HTMLTextAreaElement;
    expect(textarea.value).toContain("3 号机故障待跟进");
  });

  it("blocks saving a handover after its shift changes", async () => {
    vi.mocked(api.listTeams).mockResolvedValueOnce({ items: [team()] });
    const wrapper = await mountPage();
    await tabButton(wrapper, "交接班").trigger("click");
    await wrapper.find(".handover-card textarea").setValue("今日巡检正常");
    await cardButton(wrapper, ".handover-card", "生成草稿").trigger("click");
    await flushPromises();
    expect(api.assistantHandover).toHaveBeenCalledTimes(1);
    expect(cardButton(wrapper, ".handover-card", "保存记录").attributes("disabled")).toBeUndefined();

    await wrapper.find(".handover-card input[placeholder='班次（可选）']").setValue("夜班");
    expect(wrapper.find(".handover-card").text()).toContain("表单已修改，请重新生成后再保存");
    expect(cardButton(wrapper, ".handover-card", "保存记录").attributes("disabled")).toBeDefined();
  });

  it("blocks saving a brief after its date changes", async () => {
    vi.mocked(api.listTeams).mockResolvedValueOnce({ items: [team()] });
    const wrapper = await mountPage();
    await tabButton(wrapper, "每日简报").trigger("click");
    await cardButton(wrapper, ".brief-card", "生成简报").trigger("click");
    await flushPromises();
    expect(cardButton(wrapper, ".brief-card", "保存简报").attributes("disabled")).toBeUndefined();

    const nextDay = new Date();
    nextDay.setDate(nextDay.getDate() + 1);
    const otherDay = localDateToday(nextDay);
    expect(otherDay).not.toBe(localDateToday());
    await wrapper.find(".brief-card input[type='date']").setValue(otherDay);
    expect(wrapper.find(".brief-card").text()).toContain("表单已修改，请重新生成后再保存");
    expect(cardButton(wrapper, ".brief-card", "保存简报").attributes("disabled")).toBeDefined();
  });

  it("blocks saving generated cards after switching teams", async () => {
    vi.mocked(api.listTeams).mockResolvedValueOnce({
      items: [team("t1", "客服一组"), team("t2", "客服二组")],
    });
    const wrapper = await mountPage();
    await tabButton(wrapper, "每日简报").trigger("click");
    await cardButton(wrapper, ".brief-card", "生成简报").trigger("click");
    await flushPromises();
    expect(cardButton(wrapper, ".brief-card", "保存简报").attributes("disabled")).toBeUndefined();

    await tabButton(wrapper, "交接班").trigger("click");
    await cardButton(wrapper, ".handover-card", "生成草稿").trigger("click");
    await flushPromises();
    expect(cardButton(wrapper, ".handover-card", "保存记录").attributes("disabled")).toBeUndefined();

    await wrapper.find("header select").setValue("t2");
    expect(cardButton(wrapper, ".brief-card", "保存简报").attributes("disabled")).toBeDefined();
    expect(cardButton(wrapper, ".handover-card", "保存记录").attributes("disabled")).toBeDefined();
    expect(wrapper.find(".brief-card").text()).toContain("表单已修改，请重新生成后再保存");
    expect(wrapper.find(".handover-card").text()).toContain("表单已修改，请重新生成后再保存");
  });

  it("shows brief degradation only in the brief card", async () => {
    vi.mocked(api.listTeams).mockResolvedValueOnce({ items: [team()] });
    vi.mocked(api.assistantBrief).mockResolvedValueOnce(briefResponse(true));
    const wrapper = await mountPage();
    await tabButton(wrapper, "每日简报").trigger("click");
    await cardButton(wrapper, ".brief-card", "生成简报").trigger("click");
    await flushPromises();
    expect(wrapper.find(".brief-card .degraded").exists()).toBe(true);
    expect(wrapper.find(".chat .degraded").exists()).toBe(false);
  });

  it("warns when generated citations fail validation", async () => {
    vi.mocked(api.listTeams).mockResolvedValueOnce({ items: [team()] });
    vi.mocked(api.assistantBrief).mockResolvedValueOnce(briefResponse(false, false));
    vi.mocked(api.assistantHandover).mockResolvedValueOnce(handoverResponse(false));
    const wrapper = await mountPage();
    await tabButton(wrapper, "每日简报").trigger("click");
    await cardButton(wrapper, ".brief-card", "生成简报").trigger("click");
    await flushPromises();
    await tabButton(wrapper, "交接班").trigger("click");
    await cardButton(wrapper, ".handover-card", "生成草稿").trigger("click");
    await flushPromises();
    expect(wrapper.find(".brief-card").text()).toContain("部分引用未通过校验，已移除。");
    expect(wrapper.find(".handover-card").text()).toContain("部分引用未通过校验，已移除。");
  });
});
