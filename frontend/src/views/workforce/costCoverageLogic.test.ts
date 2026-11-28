import { describe, expect, it } from "vitest";

import {
  analyticsHints,
  costDeltaText,
  formatCost,
  gapText,
  summaryCostText,
} from "./costCoverageLogic";

function coverage(overrides: Partial<Parameters<typeof analyticsHints>[1]> = {}) {
  return {
    basis: "shift_demand" as const,
    unconfigured_shifts: [] as string[],
    overtime_warnings: [] as Parameters<typeof analyticsHints>[1]["overtime_warnings"],
    ...overrides,
  };
}

function cost(overrides: Partial<Parameters<typeof analyticsHints>[0]> = {}) {
  return { missing_hourly_cost: [] as { employee_name: string; employee_no: string }[], ...overrides };
}

describe("formatCost", () => {
  it("keeps two decimals", () => {
    expect(formatCost(1234.5)).toBe("1234.50");
    expect(formatCost(0)).toBe("0.00");
  });
});

describe("costDeltaText", () => {
  it("labels the first version", () => {
    expect(costDeltaText(null)).toBe("首个版本");
  });

  it("labels a flat delta", () => {
    expect(costDeltaText({ cost_delta: 0 })).toBe("与上一版本持平");
  });

  it("shows increases and decreases", () => {
    expect(costDeltaText({ cost_delta: 12.5 })).toBe("较上一版本 +12.50");
    expect(costDeltaText({ cost_delta: -12.5 })).toBe("较上一版本 -12.50");
  });
});

describe("gapText", () => {
  it("reports no gap when every day is covered or overstaffed", () => {
    expect(gapText([{ gap: 0 }, { gap: -2 }])).toBe("无缺口");
  });

  it("sums positive gaps without letting overstaffing offset them", () => {
    expect(gapText([{ gap: 2 }, { gap: 1 }, { gap: -5 }])).toBe("缺口 3 人班");
  });
});

describe("analyticsHints", () => {
  it("stays quiet when nothing needs attention", () => {
    expect(analyticsHints(cost(), coverage())).toEqual([]);
  });

  it("explains interval demand schedules", () => {
    expect(analyticsHints(cost(), coverage({ basis: "interval_demand" }))).toEqual([
      "该班表按时间片需求排班，不提供班次级缺口",
    ]);
  });

  it("reports missing hourly cost, unusable demands and overtime", () => {
    const hints = analyticsHints(
      cost({ missing_hourly_cost: [{ employee_name: "李四", employee_no: "E2" }] }),
      coverage({
        unconfigured_shifts: ["broken"],
        overtime_warnings: [
          {
            employee_name: "张三",
            employee_no: "E1",
            week_start: "2026-12-07",
            hours: 48,
            max_weekly_hours: 40,
          },
        ],
      }),
    );
    expect(hints).toEqual([
      "未配置时薪 1 人，未计入合计",
      "需求声明不可用：broken",
      "张三 在 2026-12-07 当周 48h 超过上限 40h",
    ]);
  });
});

describe("summaryCostText", () => {
  it("renders nothing without a publication", () => {
    expect(summaryCostText(null)).toBe("");
  });

  it("renders cost and hours", () => {
    expect(summaryCostText({ total: 320, hours: 16, missing_hourly_cost_count: 0 })).toBe(
      "本期成本 320.00 · 16h",
    );
  });

  it("appends the missing-rate count", () => {
    expect(summaryCostText({ total: 160, hours: 8, missing_hourly_cost_count: 2 })).toBe(
      "本期成本 160.00 · 8h · 2 人未配置时薪",
    );
  });
});
