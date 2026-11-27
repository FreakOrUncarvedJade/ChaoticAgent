import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import * as api from "../api/client";
import { useSessionStore } from "./session";
import type { ScheduleProblemPayload } from "../types";

vi.mock("../api/client", () => ({
  startSession: vi.fn(),
  getSession: vi.fn(),
  subscribeEvents: vi.fn(),
}));

describe("session store start", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(api.startSession).mockReset();
    vi.mocked(api.getSession).mockReset();
    vi.mocked(api.subscribeEvents).mockReset();
    vi.mocked(api.subscribeEvents).mockReturnValue(() => {});
    vi.mocked(api.getSession).mockResolvedValue({
      session_id: "s1",
      team_id: null,
      stage: "parsing",
      status: "running",
      pending_gate: null,
      solution: null,
      explanation: null,
      error: null,
      audit_versions: [],
    });
  });

  it("forwards a confirmed draft without re-parsing", async () => {
    vi.mocked(api.startSession).mockResolvedValue({ session_id: "s1", job_id: "j1" });
    const problem: ScheduleProblemPayload = {
      version: "1",
      template: "custom",
      horizon: { start: "2026-12-01", days: 7 },
      shifts: [],
      employees: [],
      constraints: [],
    };
    const store = useSessionStore();
    await store.start("咖啡店排班", { problem, problem_confirmed: true });
    expect(api.startSession).toHaveBeenCalledWith({
      requirement_text: "咖啡店排班",
      problem,
      problem_confirmed: true,
    });
    expect(store.sessionId).toBe("s1");
  });
});
