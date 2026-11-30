from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from common.models import AppSetting

RAG_SETTING_KEY = "employee_rag"
DEFAULT_DAILY_TOKEN_LIMIT = 20_000


@dataclass(frozen=True)
class EmployeeRagSettings:
    enabled: bool = True
    daily_token_limit: int = DEFAULT_DAILY_TOKEN_LIMIT


def _coerce_limit(value: object) -> int:
    try:
        limit = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_DAILY_TOKEN_LIMIT
    return limit if limit >= 1 else DEFAULT_DAILY_TOKEN_LIMIT


async def load_settings(session: AsyncSession) -> EmployeeRagSettings:
    row = await session.get(AppSetting, RAG_SETTING_KEY)
    if row is None:
        return EmployeeRagSettings()
    value = row.value or {}
    return EmployeeRagSettings(
        enabled=bool(value.get("enabled", True)),
        daily_token_limit=_coerce_limit(value.get("daily_token_limit", DEFAULT_DAILY_TOKEN_LIMIT)),
    )


async def save_settings(
    session: AsyncSession, *, enabled: bool, daily_token_limit: int
) -> EmployeeRagSettings:
    row = await session.get(AppSetting, RAG_SETTING_KEY)
    value = {"enabled": enabled, "daily_token_limit": daily_token_limit}
    if row is None:
        session.add(AppSetting(key=RAG_SETTING_KEY, value=value))
    else:
        row.value = value
    await session.commit()
    return EmployeeRagSettings(enabled=enabled, daily_token_limit=daily_token_limit)