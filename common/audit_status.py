"""审计状态机与进度映射；前端与两个服务共用。"""

IN_FLIGHT_STATUSES = (
    "pending",
    "reading",
    "retrieving",
    "analyzing",
    "verifying",
    "baseline",
    "summarizing",
    "ingesting",
)
REVIEWABLE_STATUSES = ("pending_review", "needs_review")
TERMINAL_STATUSES = ("ingested", "rejected_final", "archived", "failed", "pending_review", "needs_review")

_STAGE_PROGRESS = {
    "pending": 0,
    "reading": 10,
    "retrieving": 30,
    "analyzing": 50,
    "verifying": 70,
    "baseline": 80,
    "summarizing": 90,
    "ingesting": 95,
}


def progress_for(status: str, stage: str | None = None) -> int:
    """终态固定 100；运行中按当前阶段映射，未知阶段回退 0。"""
    if status in TERMINAL_STATUSES:
        return 100
    return _STAGE_PROGRESS.get(stage or status, 0)