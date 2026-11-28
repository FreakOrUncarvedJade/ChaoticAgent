import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

vi.mock("../api/workforce", () => ({
  assistantChat: vi.fn(),
  assistantBrief: vi.fn(),
  assistantHandover: vi.fn(),
  assistantNotice: vi.fn(),
  saveAssistantNote: vi.fn(),
  listAssistantNotes: vi.fn(),
}));

import * as api from "../api/workforce";
import type {
  AssistantChatResponse,
  BriefResponse,
  ShiftNote,
} from "../api/workforce";
import { useSupervisorAssistantStore } from "./supervisorAssistant";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

function chatResponse(): AssistantChatResponse {
  return {
    reply: "没有待处理事项",
    tool_calls: [],
    citations: [],
    citations_valid: true,
    model: "mock",
    prompt_version: "v1",
    degraded: false,
  };
}

function briefOf(title: string): BriefResponse {
  return {
    facts: {},
    narrative: { title, summary: "", highlights: [], risks: [], actions: [], citation_ids: [] },
    degraded: false,
    citations_valid: true,
  };
}

function noteOf(id: string): ShiftNote {
  return {
    id,
    team_id: "t1",
    kind: "brief",
    note_date: "2026-11-28",
    shift_id: null,
    content: {},
    status: "final",
    author_user_id: "u1",
    created_at: "2026-11-28T00:00:00Z",
  };
}

describe("supervisorAssistant store", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(api.assistantChat).mockReset().mockResolvedValue(chatResponse());
    vi.mocked(api.assistantBrief).mockReset();
    vi.mocked(api.assistantHandover).mockReset();
    vi.mocked(api.assistantNotice).mockReset();
    vi.mocked(api.saveAssistantNote).mockReset();
    vi.mocked(api.listAssistantNotes).mockReset().mockResolvedValue({ items: [] });
  });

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

  it("does not issue scene requests without a team", async () => {
    const store = useSupervisorAssistantStore();
    await store.loadBrief("", "2026-11-28");
    await store.draftHandover("", "2026-11-28", null, "x");
    await store.draftNotice("");
    expect(api.assistantBrief).not.toHaveBeenCalled();
    expect(api.assistantHandover).not.toHaveBeenCalled();
    expect(api.assistantNotice).not.toHaveBeenCalled();
    expect(store.error).toBe("");
  });

  it("does not save or list notes without a team", async () => {
    const store = useSupervisorAssistantStore();
    await store.saveNote({ team_id: "", kind: "brief", note_date: "2026-11-28", content: {} });
    await store.loadNotes("");
    expect(api.saveAssistantNote).not.toHaveBeenCalled();
    expect(api.listAssistantNotes).not.toHaveBeenCalled();
    expect(store.error).toBe("");
  });

  it("ignores a duplicate brief request while it is in flight", async () => {
    const pending = deferred<BriefResponse>();
    vi.mocked(api.assistantBrief).mockReturnValueOnce(pending.promise);
    const store = useSupervisorAssistantStore();
    const first = store.loadBrief("t1", "2026-11-28");
    const duplicate = store.loadBrief("t1", "2026-11-28");
    expect(api.assistantBrief).toHaveBeenCalledTimes(1);
    pending.resolve(briefOf("one"));
    await Promise.all([first, duplicate]);
    expect(store.brief?.narrative.title).toBe("one");
    expect(store.sceneLoading).toBe(false);
  });

  it("does not start another scene while one is in flight", async () => {
    const pending = deferred<BriefResponse>();
    vi.mocked(api.assistantBrief).mockReturnValueOnce(pending.promise);
    const store = useSupervisorAssistantStore();
    const brief = store.loadBrief("t1", "2026-11-28");
    await store.draftHandover("t1", "2026-11-28", null, "x");
    expect(api.assistantHandover).not.toHaveBeenCalled();
    pending.resolve(briefOf("brief"));
    await brief;
  });

  it("keeps the newest brief when an older request resolves later", async () => {
    const old = deferred<BriefResponse>();
    const fresh = deferred<BriefResponse>();
    vi.mocked(api.assistantBrief)
      .mockReturnValueOnce(old.promise)
      .mockReturnValueOnce(fresh.promise);
    const store = useSupervisorAssistantStore();
    const first = store.loadBrief("t1", "2026-11-27");
    const second = store.loadBrief("t1", "2026-11-28");
    expect(store.sceneLoading).toBe(true);
    fresh.resolve(briefOf("new"));
    await second;
    old.resolve(briefOf("old"));
    await first;
    expect(store.brief?.narrative.title).toBe("new");
    expect(store.sceneLoading).toBe(false);
  });

  it("drops an in-flight brief after reset", async () => {
    const pending = deferred<BriefResponse>();
    vi.mocked(api.assistantBrief).mockReturnValueOnce(pending.promise);
    const store = useSupervisorAssistantStore();
    const request = store.loadBrief("t1", "2026-11-28");
    expect(store.sceneLoading).toBe(true);
    store.reset();
    expect(store.sceneLoading).toBe(false);
    pending.resolve(briefOf("late"));
    await request;
    expect(store.brief).toBeNull();
  });

  it("keeps the saved note but reports a failed refresh", async () => {
    vi.mocked(api.saveAssistantNote).mockResolvedValueOnce(noteOf("n1"));
    vi.mocked(api.listAssistantNotes).mockRejectedValueOnce(new Error("refresh failed"));
    const store = useSupervisorAssistantStore();
    store.notes = [noteOf("old")];
    await expect(
      store.saveNote({ team_id: "t1", kind: "brief", note_date: "2026-11-28", content: {} }),
    ).resolves.toBeUndefined();
    expect(api.saveAssistantNote).toHaveBeenCalledTimes(1);
    expect(store.error).toBe("refresh failed");
    expect(store.notes.map((note) => note.id)).toEqual(["old"]);
  });

  it("keeps the chat degraded flag independent from brief generation", async () => {
    const store = useSupervisorAssistantStore();
    store.degraded = true;
    vi.mocked(api.assistantBrief).mockResolvedValueOnce(briefOf("normal"));
    await store.loadBrief("t1", "2026-11-28");
    expect(store.degraded).toBe(true);

    store.degraded = false;
    vi.mocked(api.assistantBrief).mockResolvedValueOnce({ ...briefOf("degraded"), degraded: true });
    await store.loadBrief("t1", "2026-11-29");
    expect(store.brief?.degraded).toBe(true);
    expect(store.degraded).toBe(false);
  });

  it("clears stale citations before the next reply arrives", async () => {
    const pending = deferred<AssistantChatResponse>();
    vi.mocked(api.assistantChat).mockReturnValueOnce(pending.promise);
    const store = useSupervisorAssistantStore();
    store.citations = [{ chunk_id: "old", content: "x", source: "s.md", heading: "H", score: 1 }];
    store.citationsValid = false;
    store.toolCalls = [{ name: "lookup", ok: true, summary: "s" }];
    store.degraded = true;

    const request = store.send("t1", "hi");
    expect(store.citations).toEqual([]);
    expect(store.citationsValid).toBe(true);
    expect(store.toolCalls).toEqual([]);
    expect(store.degraded).toBe(false);

    pending.resolve(chatResponse());
    await request;
  });
});
