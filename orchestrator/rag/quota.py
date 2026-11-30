import math
import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models import EmployeeRagQuota, RagUsageLog

# 配额日界按公司所在时区计算，而不是 UTC 零点。
DAY_TZ = ZoneInfo("Asia/Shanghai")
_NON_ASCII = re.compile(r"[^\x00-\x7f]")


def day_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    """返回当天 [start, end) 的 UTC 时间，供按日累计查询使用。"""
    current = (now or datetime.now(UTC)).astimezone(DAY_TZ)
    start_local = current.replace(hour=0, minute=0, second=0, microsecond=0)
    return start_local.astimezone(UTC), (start_local + timedelta(days=1)).astimezone(UTC)


def estimate_tokens(text: str) -> int:
    """粗略估算 token：中文按 1 字 1 token，ASCII 按 4 字符 1 token。"""
    if not text:
        return 0
    non_ascii = len(_NON_ASCII.findall(text))
    ascii_count = len(text) - non_ascii
    return non_ascii + math.ceil(ascii_count / 4)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def used_tokens_today(session: AsyncSession, user_id: str) -> int:
    start, end = day_bounds()
    total = await session.scalar(
        select(
            func.coalesce(
                func.sum(RagUsageLog.prompt_tokens + RagUsageLog.completion_tokens), 0
            )
        ).where(
            RagUsageLog.user_id == user_id,
            RagUsageLog.created_at >= start,
            RagUsageLog.created_at < end,
        )
    )
    return int(total or 0)


async def daily_limit_for(session: AsyncSession, user_id: str, default_limit: int) -> int:
    override = await session.get(EmployeeRagQuota, user_id)
    if override is not None and override.daily_token_limit is not None:
        return int(override.daily_token_limit)
    return default_limit


def quota_payload(*, enabled: bool, daily_limit: int, used_today: int) -> dict:
    return {
        "enabled": enabled,
        "daily_limit": daily_limit,
        "used_today": used_today,
        "remaining": max(0, daily_limit - used_today),
    }