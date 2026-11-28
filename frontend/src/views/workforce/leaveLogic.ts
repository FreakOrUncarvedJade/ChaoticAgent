export interface LeaveImpactView {
  assignment_count: number;
  publications: { version: number }[];
}

export function leaveStatusText(status: string): string {
  if (status === "pending") return "待审批";
  if (status === "approved") return "已批准";
  if (status === "rejected") return "未通过";
  return status;
}

export function leaveImpactText(impact: LeaveImpactView | null | undefined): string {
  if (!impact || impact.assignment_count === 0) return "不影响已发布班表";
  const versions = [...new Set(impact.publications.map((item) => item.version))]
    .sort((left, right) => left - right)
    .map((version) => `v${version}`)
    .join("、");
  return `影响 ${impact.assignment_count} 个班次（${versions}）`;
}

export function canDecide(status: string): boolean {
  return status === "pending";
}

export function validateLeaveForm(
  form: { start: string; end: string; reason: string },
  today: string,
): string[] {
  const errors: string[] = [];
  if (!form.start || !form.end) {
    errors.push("请选择请假起止日期");
    return errors;
  }
  if (form.start > form.end) errors.push("开始日期不能晚于结束日期");
  if (form.start < today) errors.push("不能为过去的日期请假");
  if (form.reason.trim().length < 2) errors.push("请假原因至少 2 个字");
  if (form.reason.trim().length > 300) errors.push("请假原因不能超过 300 字");
  return errors;
}
