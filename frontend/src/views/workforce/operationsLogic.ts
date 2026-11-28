export interface TeamOption {
  id: string;
  name: string;
}

export function resolveInitialTeam(
  teams: TeamOption[],
  teamQuery: string | undefined,
): { teamId: string; notice: string } {
  if (!teams.length) return { teamId: "", notice: "" };
  if (!teamQuery) return { teamId: teams[0].id, notice: "" };
  const requested = teams.find((team) => team.id === teamQuery);
  if (requested) return { teamId: requested.id, notice: "" };
  return {
    teamId: teams[0].id,
    notice: `该团队不可访问，已切换到 ${teams[0].name}`,
  };
}

export function canRemind(
  detail: { status: string } | null,
  counts: { pending: number },
): boolean {
  return detail?.status === "published" && counts.pending > 0;
}

export function summaryEmptyText(teamCount: number, itemCount: number): string {
  if (itemCount > 0) return "";
  if (teamCount === 0) return "暂无团队。请先到「团队排班」创建团队并发布班表。";
  return "所有团队都已处理完，暂无待办。";
}
