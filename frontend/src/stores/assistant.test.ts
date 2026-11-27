import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useAssistantStore } from "./assistant";
import * as api from "../api/client";

vi.mock("../api/client", () => ({
  assistantNext: vi.fn(),
}));

describe("assistant store", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(api.assistantNext).mockReset();
  });

  it("sends a message and stores questions and draft", async () => {
    vi.mocked(api.assistantNext).mockResolvedValue({
      reply: "还需要班次",
      questions: [{ id: "shifts", prompt: "几班？", options: ["两班", "三班"], allow_free_text: true }],
      draft: null,
      gaps: [{ field: "shifts", label: "班次", blocking: true }],
      assumptions: [],
      ready: false,
      validation: null,
      assistant_version: "1",
    });
    const store = useAssistantStore();
    await store.send("咖啡店排班");
    expect(api.assistantNext).toHaveBeenCalledTimes(1);
    expect(store.messages).toHaveLength(2);
    expect(store.questions[0].id).toBe("shifts");
    expect(store.ready).toBe(false);
  });

  it("reset clears messages and draft", async () => {
    vi.mocked(api.assistantNext).mockResolvedValue({
      reply: "继续",
      questions: [],
      draft: null,
      gaps: [],
      assumptions: [],
      ready: false,
      validation: null,
      assistant_version: "1",
    });
    const store = useAssistantStore();
    await store.send("排班");
    store.reset();
    expect(store.messages).toHaveLength(0);
    expect(store.draft).toBeNull();
  });
});
