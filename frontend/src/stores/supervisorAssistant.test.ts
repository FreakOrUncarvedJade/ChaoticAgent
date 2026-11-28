import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

vi.mock("../api/workforce", () => ({
  assistantChat: vi.fn(async () => ({
    reply: "没有待处理事项",
    tool_calls: [],
    citations: [],
    citations_valid: true,
    model: "mock",
    prompt_version: "v1",
    degraded: false,
  })),
  assistantBrief: vi.fn(),
  assistantHandover: vi.fn(),
  assistantNotice: vi.fn(),
  saveAssistantNote: vi.fn(),
  listAssistantNotes: vi.fn(async () => ({ items: [] })),
}));

import * as api from "../api/workforce";
import { useSupervisorAssistantStore } from "./supervisorAssistant";

describe("supervisorAssistant store", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("appends user and assistant messages", async () => {
    const store = useSupervisorAssistantStore();
    await store.send("t1", "今天有什么要处理的？");
    expect(store.messages.map((m) => m.content)).toEqual(["今天有什么要处理的？", "没有待处理事项"]);
  });

  it("rolls back the user message on failure", async () => {
    vi.mocked(api.assistantChat).mockRejectedValueOnce(new Error("boom"));
    const store = useSupervisorAssistantStore();
    await store.send("t1", "hi");
    expect(store.messages).toHaveLength(0);
    expect(store.error).toBeTruthy();
  });
});
