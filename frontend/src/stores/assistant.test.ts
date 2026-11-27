import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useAssistantStore } from "./assistant";
import * as api from "../api/client";
import type { AssistantMessage, AssistantResponse, ScheduleProblemPayload } from "../types";

vi.mock("../api/client", () => ({
  assistantNext: vi.fn(),
}));

const draft: ScheduleProblemPayload = {
  version: "1",
  template: "custom",
  horizon: { start: "2026-12-01", days: 7 },
  shifts: [],
  employees: [],
  constraints: [],
};

function response(overrides: Partial<AssistantResponse> = {}): AssistantResponse {
  return {
    reply: "继续",
    questions: [],
    draft: null,
    gaps: [],
    assumptions: [],
    ready: false,
    validation: null,
    assistant_version: "1",
    ...overrides,
  };
}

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
    vi.mocked(api.assistantNext).mockResolvedValue(response());
    const store = useAssistantStore();
    await store.send("排班");
    store.reset();
    expect(store.messages).toHaveLength(0);
    expect(store.draft).toBeNull();
  });

  it("canConfirm requires a ready draft, passing validation and no in-flight request", async () => {
    const store = useAssistantStore();
    store.draft = draft;
    store.ready = true;
    store.validation = { ok: true, issues: [], stats: {} };
    expect(store.canConfirm).toBe(true);

    store.validation = { ok: false, issues: [], stats: {} };
    expect(store.canConfirm).toBe(false);

    store.validation = null;
    expect(store.canConfirm).toBe(false);

    store.validation = { ok: true, issues: [], stats: {} };
    let resolveResponse: (value: AssistantResponse) => void = () => {};
    vi.mocked(api.assistantNext).mockReturnValue(
      new Promise<AssistantResponse>((resolve) => {
        resolveResponse = resolve;
      }),
    );
    const pending = store.send("再补充一点");
    expect(store.loading).toBe(true);
    expect(store.canConfirm).toBe(false);
    resolveResponse(response({ draft, ready: true, validation: { ok: true, issues: [], stats: {} } }));
    await pending;
    expect(store.canConfirm).toBe(true);
  });

  it("discards a response that arrives after reset", async () => {
    let resolveResponse: (value: AssistantResponse) => void = () => {};
    vi.mocked(api.assistantNext).mockReturnValue(
      new Promise<AssistantResponse>((resolve) => {
        resolveResponse = resolve;
      }),
    );
    const store = useAssistantStore();
    const pending = store.send("咖啡店排班");
    store.reset();
    resolveResponse(response({ reply: "迟到的回复", draft, ready: true }));
    await pending;
    expect(store.messages).toHaveLength(0);
    expect(store.draft).toBeNull();
    expect(store.ready).toBe(false);
    expect(store.loading).toBe(false);
  });

  it("removes the pending user message when the request fails", async () => {
    vi.mocked(api.assistantNext).mockRejectedValue(new Error("网络错误"));
    const store = useAssistantStore();
    await store.send("咖啡店排班");
    expect(store.messages).toHaveLength(0);
    expect(store.error).toBe("网络错误");
    expect(store.loading).toBe(false);
  });

  it("caps the outgoing history at 20 messages while keeping the first user description", async () => {
    vi.mocked(api.assistantNext).mockResolvedValue(response());
    const store = useAssistantStore();
    const history: AssistantMessage[] = [{ role: "user", content: "第一条描述" }];
    for (let i = 0; i < 24; i += 1) {
      history.push({ role: i % 2 === 0 ? "assistant" : "user", content: `历史 ${i}` });
    }
    store.messages = history;

    await store.send("最新修改");

    const sent = vi.mocked(api.assistantNext).mock.calls[0][0].messages;
    expect(sent.length).toBeLessThanOrEqual(20);
    expect(sent[0].content).toBe("第一条描述");
    expect(sent[sent.length - 1].content).toBe("最新修改");
    // 顺序保持与本地消息一致（同一子序列，不重排）
    const positions = sent.map((message) => store.messages.indexOf(message));
    expect(positions).toEqual([...positions].sort((a, b) => a - b));
  });

  it("starts a revision conversation from the confirmed draft and review comment", async () => {
    vi.mocked(api.assistantNext).mockResolvedValue(response({ draft, reply: "已生成" }));
    const store = useAssistantStore();
    await store.send("初始需求");
    const confirmed = store.draft;

    vi.mocked(api.assistantNext).mockResolvedValue(
      response({ draft: { ...draft, template: "revised" }, reply: "已修改" }),
    );
    await store.revise("晚班太多，最多两人");

    expect(store.messages[0].role).toBe("user");
    expect(store.messages[0].content).toContain("晚班太多，最多两人");
    expect(vi.mocked(api.assistantNext).mock.calls[1][0].draft).toEqual(confirmed);
    expect(store.draft?.template).toBe("revised");
    expect(store.confirmedSessionId).toBeNull();
  });

  it("tracks the confirmed session id and clears it on reset", () => {
    const store = useAssistantStore();
    store.markConfirmed("sess-1");
    expect(store.confirmedSessionId).toBe("sess-1");
    store.reset();
    expect(store.confirmedSessionId).toBeNull();
  });
});
