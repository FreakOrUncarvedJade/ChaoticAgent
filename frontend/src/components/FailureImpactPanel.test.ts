// @vitest-environment jsdom
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import FailureImpactPanel from "./FailureImpactPanel.vue";

const impact = {
  index: 0,
  type: "coverage",
  label: "覆盖要求（每班次在岗人数）",
  level: "hard",
  employee_ids: ["e1", "e2"],
  dates: ["2026-12-07"],
  suggestion: "增加可排班员工，或下调相关班次的最低人数 / 放宽技能要求",
};

describe("FailureImpactPanel", () => {
  it("renders impact scope and suggestion", () => {
    const wrapper = mount(FailureImpactPanel, {
      props: { impacts: [impact], messages: [] },
    });

    expect(wrapper.text()).toContain("失败影响分析");
    expect(wrapper.text()).toContain("硬约束");
    expect(wrapper.text()).toContain("e1、e2");
    expect(wrapper.text()).toContain("2026-12-07");
    expect(wrapper.text()).toContain("增加可排班员工");
  });

  it("renders precheck messages without impacts", () => {
    const wrapper = mount(FailureImpactPanel, {
      props: { impacts: [], messages: ["班次需求超过可用人力"] },
    });

    expect(wrapper.text()).toContain("班次需求超过可用人力");
  });

  it("renders nothing when there is no failure detail", () => {
    const wrapper = mount(FailureImpactPanel, { props: { impacts: [], messages: [] } });

    expect(wrapper.text()).toBe("");
  });
});