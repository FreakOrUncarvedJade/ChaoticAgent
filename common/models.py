from datetime import UTC, date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from common.audit_status import IN_FLIGHT_STATUSES
from common.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(24), index=True, default="pending")
    idempotency_key: Mapped[str | None] = mapped_column(String(96), unique=True, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    session_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ArtifactVersion(Base):
    __tablename__ = "artifact_versions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), index=True)
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    actor: Mapped[str] = mapped_column(String(64), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReviewEvent(Base):
    __tablename__ = "review_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), index=True)
    gate: Mapped[str] = mapped_column(String(24))
    decision: Mapped[str] = mapped_column(String(16))
    comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    actor: Mapped[str] = mapped_column(String(64), default="admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ScheduleSession(Base):
    __tablename__ = "schedule_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    requirement_text: Mapped[str] = mapped_column(String(4000))
    scenario_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    team_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    base_problem: Mapped[dict] = mapped_column(JSON, default=dict)
    stage: Mapped[str] = mapped_column(String(40), default="created")
    latest_job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pending_gate: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 自然语言改班在结果 gate 上确认后的排班；审核提交时带入 resume，发布/驳回后清空。
    edited_solution: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AssistantEditDraft(Base):
    """自然语言改班草稿：确认前仅记录，可放弃；确认后写入会话的 edited_solution。"""

    __tablename__ = "assistant_edit_drafts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), index=True)
    instruction: Mapped[str] = mapped_column(String(500))
    ops: Mapped[list] = mapped_column(JSON, default=list)
    changes: Mapped[list] = mapped_column(JSON, default=list)
    solution: Mapped[list] = mapped_column(JSON, default=list)
    violations: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(24), default="proposed")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SessionEvent(Base):
    """会话进度事件：每次状态/阶段变化追加一行，SSE 按自增 id 顺序回放。

    仅靠轮询快照会合并两次轮询之间的变化；落库后配合 ``Last-Event-ID`` 可保证不丢事件、
    断线也能续传。
    """

    __tablename__ = "session_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(40), index=True)
    stage: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SchedulePeriod(Base):
    """计划周期：同一 plan_id 下按排班周期串联，供自动累积公平历史使用。

    ``id`` = ``{plan_id}:{period_start}``，主键即“同计划同周期只能有一个会话”。
    只有审核通过、真正发布（``published_version`` 非空）的周期才参与“上一周期”查找。
    """

    __tablename__ = "schedule_periods"

    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    plan_id: Mapped[str] = mapped_column(String(64), index=True)
    period_start: Mapped[date] = mapped_column(Date, index=True)
    period_end: Mapped[date] = mapped_column(Date)
    session_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    # 本期实际使用的历史计数（显式传入或自动取上一周期）
    history_used: Mapped[dict] = mapped_column(JSON, default=dict)
    # 本期发布后累计出的计数 = history_used + 本期排班计数，供下一周期读取
    history_next: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 溯源：auto / explicit / disabled / none、上一周期会话与版本
    source: Mapped[dict] = mapped_column(JSON, default=dict)
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AutoScheduleRun(Base):
    """自动排班执行记录：team_id + period_start 唯一，保证同一周期只自动创建一次会话。"""

    __tablename__ = "auto_schedule_runs"
    __table_args__ = (
        UniqueConstraint("team_id", "period_start", name="uq_auto_schedule_team_period"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(40), index=True)
    period_start: Mapped[date] = mapped_column(Date)
    days: Mapped[int] = mapped_column(Integer)
    session_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # created / failed；失败记录保留，避免对同一周期反复重试造成会话堆积
    status: Mapped[str] = mapped_column(String(24), default="created")
    message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(40), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class DocAudit(Base):
    """待入库文档的审计任务；与 Job(kind='doc_audit') 通过 payload.audit_id 关联。"""

    __tablename__ = "doc_audit"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    scope: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(120))
    content_hash: Mapped[str] = mapped_column(String(64))
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    stage: Mapped[str] = mapped_column(String(24), default="pending")
    verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)
    risk_score: Mapped[int] = mapped_column(Integer, default=0)
    token_usage: Mapped[int] = mapped_column(Integer, default=0)
    budget_exceeded: Mapped[bool] = mapped_column(Boolean, default=False)
    report_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    isolated_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), default="admin")
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_action: Mapped[str | None] = mapped_column(String(16), nullable=True)
    review_comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DocAuditFinding(Base):
    """审计风险明细；确定性命中与 LLM 命中共用同一张表。"""

    __tablename__ = "doc_audit_finding"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    audit_id: Mapped[str] = mapped_column(String(40), index=True)
    dimension: Mapped[str] = mapped_column(String(24))
    severity: Mapped[str] = mapped_column(String(16))
    quote: Mapped[str] = mapped_column(String(1000))
    reason: Mapped[str] = mapped_column(String(1000))
    confidence: Mapped[int] = mapped_column(Integer, default=0)
    agent: Mapped[str] = mapped_column(String(16), default="analyst")
    verified_status: Mapped[str] = mapped_column(String(16), default="pending")
    rationale: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EmployeeRagQuota(Base):
    """员工制度问答的每日 token 额度覆盖；未设置时使用全局默认额度。"""

    __tablename__ = "employee_rag_quotas"

    user_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    daily_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class TraceSpan(Base):
    """调用链 span：HTTP 请求、编排节点、LLM 调用统一落表，按 trace_id 串成一条链路。

    参照 AllFusion 的 trace_span 设计：只追加、不更新；attrs 存结构化摘要，
    prompt/回答等正文默认只保留长度，避免敏感内容落库。
    """

    __tablename__ = "trace_spans"
    __table_args__ = (
        Index("ix_trace_spans_trace_id_id", "trace_id", "id"),
        Index("ix_trace_spans_session_id_id", "session_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    trace_id: Mapped[str] = mapped_column(String(32))
    span_id: Mapped[str] = mapped_column(String(16))
    parent_span_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    service: Mapped[str] = mapped_column(String(32), default="")
    node: Mapped[str] = mapped_column(String(80), default="")
    kind: Mapped[str] = mapped_column(String(16), default="node")
    status: Mapped[str] = mapped_column(String(16), default="ok")
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    session_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    thread_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attrs: Mapped[dict] = mapped_column(JSON, default=dict)


class RagUsageLog(Base):
    """员工制度问答记录：按日累计 token 消耗，同时提供个人问答历史。"""

    __tablename__ = "rag_usage_logs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(40), index=True)
    username: Mapped[str] = mapped_column(String(64))
    question: Mapped[str] = mapped_column(String(100))
    answer: Mapped[str] = mapped_column(String(8000))
    citations: Mapped[list] = mapped_column(JSON, default=list)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    # provider 未回传 usage 时按字数估算，标记出来避免误当精确值。
    estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class ScheduleTemplate(Base):
    """User-created scheduling template; payload is a full ScheduleProblem document."""

    __tablename__ = "schedule_templates"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


Index("ux_schedule_templates_name_lower", func.lower(ScheduleTemplate.name), unique=True)
Index("ix_session_events_session_id_id", SessionEvent.session_id, SessionEvent.id)
Index("ix_doc_audit_scope_status_created", DocAudit.scope, DocAudit.status, DocAudit.created_at)
Index("ix_doc_audit_finding_audit_dim", DocAuditFinding.audit_id, DocAuditFinding.dimension)
# 同名文档在途审计只能有一条；局部唯一索引做数据库级兜底，避免上传接口的 TOCTOU 竞态。
Index(
    "uq_doc_audit_in_flight_name",
    DocAudit.scope,
    DocAudit.name,
    unique=True,
    sqlite_where=DocAudit.status.in_(IN_FLIGHT_STATUSES),
    postgresql_where=DocAudit.status.in_(IN_FLIGHT_STATUSES),
)
