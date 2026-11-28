// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("../../api/workforce", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/workforce")>();
  return {
    ...actual,
    listTeams: vi.fn(async () => ({ items: [] })),
    assistantChat: vi.fn(async () => ({ reply: "ok", tool_calls: [], citations: [], citations_valid: true, model: "m", prompt_version: "v", degraded: false })),
  };
});

import SupervisorAssistantPage from "./SupervisorAssistantPage.vue";

describe("SupervisorAssistantPage", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("prompts for a team before sending", async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/workforce/assistant", component: SupervisorAssistantPage }],
    });
    await router.push("/workforce/assistant");
    const wrapper = mount(SupervisorAssistantPage, { global: { plugins: [router] } });
    await flushPromises();
    await wrapper.find("textarea").setValue("今天有什么要处理的？");
    await wrapper.find("form").trigger("submit");
    expect(wrapper.text()).toContain("请先选择团队");
  });
});
