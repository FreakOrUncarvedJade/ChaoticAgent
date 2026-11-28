export interface SwapOwnerView {
  employee_id: string;
}

export interface SwapStatusView {
  status: string;
  requester: SwapOwnerView;
  target: SwapOwnerView;
}

export interface ViolationView {
  code?: string;
  message: string;
}

const STATUS_LABELS: Record<string, string> = {
  pending_target: "等待对方确认",
  pending_manager: "待主管审批",
  approved: "已生效",
  rejected: "已拒绝",
  cancelled: "已撤回",
};

export function swapStatusText(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function swapKindText(kind: string): string {
  if (kind === "swap") return "换班";
  if (kind === "giveaway") return "转让";
  return kind;
}

export function canTargetDecide(
  request: SwapStatusView,
  myEmployeeId: string | null | undefined,
): boolean {
  return request.status === "pending_target" && request.target.employee_id === myEmployeeId;
}

export function canCancel(
  request: SwapStatusView,
  myEmployeeId: string | null | undefined,
): boolean {
  return request.status === "pending_target" && request.requester.employee_id === myEmployeeId;
}

export function swapViolationText(
  violations: ViolationView[] | null | undefined,
): string {
  if (!violations || !violations.length) return "";
  return violations.map((item) => item.message).join("；");
}
