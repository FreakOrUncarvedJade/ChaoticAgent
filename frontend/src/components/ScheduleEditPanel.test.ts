// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as client from "../api/client";
import ScheduleEditPanel from "./ScheduleEditPanel.vue";

vi.mock("../api/client", () => ({
  ApiError: class ApiError extends Error {},
  proposeScheduleEdit: vi.fn(),
  confirmScheduleEdit: vi.fn(),
  discardScheduleEdit: vi.fn(),
}));

const proposal = {
  draft_id: "edt_1",
  reply: "已把 e1 的早班改为夜班",
  ops: [],
  changes: [
    {
      op: "move" as const,
      employee_id: "e1",
      date: "2026-12-07",
      from_shift_id: "morning",
      to_employee_id: "e1",
      to_date: "2026-12-07",
      to_shift_id: "night",
    },
  ],
  violations: [],
  errors: [],
  preview: [],
};

describe("ScheduleEditPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("proposes an edit, renders changes and confirms it", async () => {
    vi.mocked(client.proposeScheduleEdit).mockResolvedValue(proposal);
    vi.mocked(client.confirmScheduleEdit).mockResolvedValue({ status: "applied" });
    const wrapper = mount(ScheduleEditPanel, { props: { sessionId: "ses_1" } });

    await wrapper.find("textarea").setValue("把 e1 早班改夜班");
    await wrapper.find("form").trigger("submit");
    await flushPromises();

    expect(client.proposeScheduleEdit).toHaveBeenCalledWith("ses_1", "把 e1 早班改夜班");
    expect(wrapper.text()).toContain("已把 e1 的早班改为夜班");
    expect(wrapper.text()).toContain("把 e1 在 2026-12-07 的 morning 改为 e1 在 2026-12-07 的 night");

    await wrapper.find(".btn-apply").trigger("click");
    await flushPromises();

    expect(client.confirmScheduleEdit).toHaveBeenCalledWith("ses_1", "edt_1");
    expect(wrapper.emitted("applied")).toBeTruthy();
  });

  it("blocks confirmation when the proposal violates hard constraints", async () => {
    vi.mocked(client.proposeScheduleEdit).mockResolvedValue({
      ...proposal,
      violations: [
        {
          constraint_index: 0,
          constraint_type: "max_one_shift_per_day",
          message: "员工同一天只能排一个班次",
          details: {},
        },
      ],
    });
    const wrapper = mount(ScheduleEditPanel, { props: { sessionId: "ses_1" } });

    await wrapper.find("textarea").setValue("把早班给 e2");
    await wrapper.find("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("该方案违反硬约束，无法应用");
    expect(wrapper.text()).toContain("员工同一天只能排一个班次");
    expect(wrapper.find(".btn-apply").attributes("disabled")).toBeDefined();
  });

  it("shows an error when the assistant request fails", async () => {
    vi.mocked(client.proposeScheduleEdit).mockRejectedValue(new Error("AI 改班暂时不可用，请稍后重试"));
    const wrapper = mount(ScheduleEditPanel, { props: { sessionId: "ses_1" } });

    await wrapper.find("textarea").setValue("改一下");
    await wrapper.find("form").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("AI 改班暂时不可用");
  });

  it("discards a proposal", async () => {
    vi.mocked(client.proposeScheduleEdit).mockResolvedValue(proposal);
    vi.mocked(client.discardScheduleEdit).mockResolvedValue({ status: "discarded" });
    const wrapper = mount(ScheduleEditPanel, { props: { sessionId: "ses_1" } });

    await wrapper.find("textarea").setValue("把 e1 早班改夜班");
    await wrapper.find("form").trigger("submit");
    await flushPromises();
    await wrapper.find(".btn-discard").trigger("click");
    await flushPromises();

    expect(client.discardScheduleEdit).toHaveBeenCalledWith("ses_1", "edt_1");
    expect(wrapper.text()).not.toContain("已把 e1 的早班改为夜班");
  });
});