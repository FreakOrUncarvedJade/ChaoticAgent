// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client";
import EmployeeRagSettingsPage from "./EmployeeRagSettingsPage.vue";

vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>("../api/client");
  return {
    ...actual,
    getEmployeeRagSettings: vi.fn(),
    saveEmployeeRagSettings: vi.fn(),
    listRagQuotas: vi.fn(),
    setRagQuota: vi.fn(),
    getRagUsage: vi.fn(),
    listKbDocuments: vi.fn(),
    uploadKbDocument: vi.fn(),
    deleteKbDocument: vi.fn(),
    reindexKb: vi.fn(),
  };
});

const settings = { enabled: true, daily_token_limit: 20000, updated_at: null };

const quotas = {
  daily_limit: 20000,
  items: [
    {
      user_id: "usr_1",
      username: "emp1",
      daily_token_limit: null,
      effective_limit: 20000,
      used_today: 1200,
      remaining: 18800,
    },
  ],
};

const usage = {
  total_requests: 3,
  total_tokens: 450,
  days: [{ date: "2026-11-30", requests: 3, tokens: 450 }],
};

const listing = {
  documents: [
    {
      name: "leave.md",
      size_bytes: 128,
      modified_at: "2026-11-30T08:00:00Z",
      chunks: 2,
      indexed: true,
    },
  ],
  corpus_version: "abc",
  semantic_available: true,
  rerank_available: false,
  chunks: 2,
};

function mountPage() {
  return mount(EmployeeRagSettingsPage);
}

describe("EmployeeRagSettingsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(client.getEmployeeRagSettings).mockResolvedValue(settings);
    vi.mocked(client.listRagQuotas).mockResolvedValue(quotas);
    vi.mocked(client.getRagUsage).mockResolvedValue(usage);
    vi.mocked(client.listKbDocuments).mockResolvedValue(listing);
    vi.mocked(client.saveEmployeeRagSettings).mockResolvedValue(settings);
    vi.mocked(client.setRagQuota).mockResolvedValue({ username: "emp1", daily_token_limit: 800 });
  });

  it("loads settings, quotas and employee documents", async () => {
    const wrapper = mountPage();
    await flushPromises();
    expect(client.listKbDocuments).toHaveBeenCalledWith("employee");
    expect((wrapper.get('[data-testid="rag-enabled"]').element as HTMLInputElement).checked).toBe(true);
    expect(wrapper.text()).toContain("emp1");
    expect(wrapper.text()).toContain("leave.md");
    expect(wrapper.text()).toContain("450");
  });

  it("saves global settings", async () => {
    const wrapper = mountPage();
    await flushPromises();
    await wrapper.get('[data-testid="rag-enabled"]').setValue(false);
    await wrapper.get('[data-testid="rag-daily-limit"]').setValue("8000");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(client.saveEmployeeRagSettings).toHaveBeenCalledWith({
      enabled: false,
      daily_token_limit: 8000,
    });
  });

  it("saves a per-user quota override and clears it when empty", async () => {
    const wrapper = mountPage();
    await flushPromises();
    const input = wrapper.get('[data-testid="rag-quota-emp1"]');
    await input.setValue("800");
    await wrapper.get("tbody button").trigger("click");
    await flushPromises();
    expect(client.setRagQuota).toHaveBeenCalledWith("emp1", 800);

    vi.mocked(client.listRagQuotas).mockResolvedValue({
      daily_limit: 20000,
      items: [{ ...quotas.items[0], daily_token_limit: 800, effective_limit: 800 }],
    });
    await flushPromises();
    const refreshed = wrapper.get('[data-testid="rag-quota-emp1"]');
    await refreshed.setValue("");
    await wrapper.get("tbody button").trigger("click");
    await flushPromises();
    expect(client.setRagQuota).toHaveBeenLastCalledWith("emp1", null);
  });
});