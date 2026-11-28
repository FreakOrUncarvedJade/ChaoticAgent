import { afterEach, describe, expect, it, vi } from "vitest";

import { createTeam, humanizeWorkforceError } from "./workforce";

describe("humanizeWorkforceError", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("maps known backend error codes", () => {
    expect(humanizeWorkforceError("employee_no_exists")).toBe("工号已存在");
    expect(humanizeWorkforceError("team_name_exists")).toBe("团队名称已存在");
    expect(humanizeWorkforceError("availability_overlap")).toBe(
      "该员工在该日期已有可用性记录",
    );
    expect(humanizeWorkforceError("account_exists")).toBe("该员工已开通账号");
    expect(humanizeWorkforceError("not_found")).toBe("资源不存在或无权访问");
    expect(humanizeWorkforceError("invalid_time")).toBe("时间格式或时段无效");
    expect(humanizeWorkforceError("employee_not_in_team")).toBe("员工不属于该团队");
    expect(humanizeWorkforceError("empty_schedule")).toBe("班表为空，无法发布");
    expect(humanizeWorkforceError("decline_reason_required")).toBe("拒绝原因至少 4 个字");
  });

  it("maps a FastAPI 422 array detail to a form hint", () => {
    expect(
      humanizeWorkforceError([
        {
          loc: ["body", "employee_no"],
          msg: "field required",
          type: "value_error.missing",
        },
      ]),
    ).toBe("输入有误，请检查表单");
  });

  it("maps an object detail that carries a code", () => {
    expect(humanizeWorkforceError({ code: "swap_stale", violations: [] })).toBe(
      "班表已变化，请刷新后重试",
    );
    expect(humanizeWorkforceError({ code: "swap_rule_violation", violations: [] })).toBe(
      "换班不符合规则，请查看具体原因",
    );
    expect(humanizeWorkforceError({ code: "unknown", violations: [] })).toBe(
      "操作失败，请稍后重试",
    );
  });

  it("maps assistant failure codes surfaced by SsaError envelopes", () => {
    expect(humanizeWorkforceError({ code: "assistant_upstream_error", message: "x" })).toBe(
      "AI 服务暂时不可用，请稍后重试",
    );
    expect(humanizeWorkforceError({ code: "kb_not_configured", message: "x" })).toBe(
      "知识库未配置，请联系管理员",
    );
    expect(humanizeWorkforceError({ code: "kb_upstream_error", message: "x" })).toBe(
      "知识库服务暂时不可用，请稍后重试",
    );
    expect(humanizeWorkforceError({ code: "assistant_rate_limited", message: "x" })).toBe(
      "操作过于频繁，请稍后再试",
    );
    expect(humanizeWorkforceError({ code: "ssa_error", message: "服务内部错误" })).toBe(
      "服务内部错误",
    );
  });

  it("reads a top-level SsaError body without a detail wrapper", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              code: "assistant_upstream_error",
              message: "AI 助手暂时不可用，请稍后重试",
              details: {},
            }),
            { status: 502, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );

    await expect(createTeam({ name: "A 店" })).rejects.toThrow(
      "AI 服务暂时不可用，请稍后重试",
    );
  });

  it("falls back for unknown or missing detail", () => {
    expect(humanizeWorkforceError("unknown_code")).toBe("操作失败，请稍后重试");
    expect(humanizeWorkforceError(undefined)).toBe("操作失败，请稍后重试");
    expect(humanizeWorkforceError(null)).toBe("操作失败，请稍后重试");
    expect(humanizeWorkforceError({ message: "boom" })).toBe("操作失败，请稍后重试");
  });

  it("throws a humanized WorkforceApiError from the request layer", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "team_name_exists" }), {
            status: 409,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );

    await expect(createTeam({ name: "A 店" })).rejects.toThrow("团队名称已存在");
  });
});
