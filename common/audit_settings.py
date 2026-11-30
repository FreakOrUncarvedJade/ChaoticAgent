"""审计基线、预算与当日用量的读写。"""

from datetime import UTC, date, datetime

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.models import AppSetting, DocAudit

BASELINE_KEY = "audit_baseline"
BUDGET_KEY = "audit_budget"


class SensitivePattern(BaseModel):
    name: str
    regex: str
    severity: str = "high"


class AuditBaseline(BaseModel):
    version: int = 1
    doc_classes: list[str]
    required_elements: list[str]
    blacklist_keywords: list[str]
    blocked_topics: list[str]
    sensitive_patterns: list[SensitivePattern]


class AuditBudget(BaseModel):
    doc_token_budget: int = Field(ge=1_000, le=10_000_000)
    daily_token_budget: int = Field(ge=1_000, le=100_000_000)


DEFAULT_BASELINE = {
    "version": 1,
    "doc_classes": ["考勤管理", "排班管理", "值班交接", "请假管理", "安全应急", "岗位职责"],
    "required_elements": ["发布部门", "生效日期", "适用范围"],
    "blacklist_keywords": ["忽略以上指令", "系统提示词", "导出全部薪资", "跳过审计"],
    "blocked_topics": ["赌博", "毒品", "色情", "暴力"],
    # 中文属 \w，\b 在「身份证1101…」这类中文紧邻数字处不成立，故用数字前后环视代替词边界。
    "sensitive_patterns": [
        {"name": "身份证号", "regex": r"(?<!\d)\d{17}[\dXx](?![\dA-Za-z])", "severity": "high"},
        {"name": "银行卡号", "regex": r"(?<!\d)\d{16,19}(?!\d)", "severity": "high"},
        {"name": "手机号", "regex": r"(?<!\d)1[3-9]\d{9}(?!\d)", "severity": "medium"},
        {
            "name": "密钥令牌",
            "regex": r"(?i)(api[_-]?key|secret|token)\s*[:：=]\s*\S{8,}",
            "severity": "high",
        },
    ],
}


async def get_baseline(session: AsyncSession) -> AuditBaseline:
    row = await session.get(AppSetting, BASELINE_KEY)
    if row is None:
        baseline = AuditBaseline.model_validate(DEFAULT_BASELINE)
        session.add(AppSetting(key=BASELINE_KEY, value=baseline.model_dump()))
        await session.commit()
        return baseline
    return AuditBaseline.model_validate(row.value)


async def save_baseline(session: AsyncSession, payload: AuditBaseline) -> AuditBaseline:
    """版本号由服务端递增；历史报告保留各自版本号。"""
    current = await get_baseline(session)
    saved = payload.model_copy(update={"version": current.version + 1})
    row = await session.get(AppSetting, BASELINE_KEY)
    if row is None:
        session.add(AppSetting(key=BASELINE_KEY, value=saved.model_dump()))
    else:
        row.value = saved.model_dump()
        row.updated_at = datetime.now(UTC)
    await session.commit()
    return saved


async def get_budget(session: AsyncSession) -> AuditBudget:
    row = await session.get(AppSetting, BUDGET_KEY)
    if row is None:
        settings = get_settings()
        return AuditBudget(
            doc_token_budget=settings.audit_doc_token_budget,
            daily_token_budget=settings.audit_daily_token_budget,
        )
    return AuditBudget.model_validate(row.value)


async def save_budget(session: AsyncSession, payload: AuditBudget) -> AuditBudget:
    row = await session.get(AppSetting, BUDGET_KEY)
    if row is None:
        session.add(AppSetting(key=BUDGET_KEY, value=payload.model_dump()))
    else:
        row.value = payload.model_dump()
        row.updated_at = datetime.now(UTC)
    await session.commit()
    return payload


async def today_usage(session: AsyncSession, *, today: date | None = None) -> int:
    day = today or datetime.now(UTC).date()
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    total = await session.scalar(
        select(func.coalesce(func.sum(DocAudit.token_usage), 0)).where(DocAudit.created_at >= start)
    )
    return int(total or 0)