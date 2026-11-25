from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ssa.common.db import Base
from ssa.common.models import utcnow


class Scenario(Base):
    """场景持久化模型（ORM）。"""

    __tablename__ = "scenarios"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    template: Mapped[str] = mapped_column(String(32), index=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DemandInterval(Base):
    """到岗需求区间持久化模型（ORM）。

    与 ``ssa.data.demand.DemandInterval`` 同名但职责不同：后者是 CSV 导入用的轻量 DTO。
    """

    __tablename__ = "demand_intervals"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    date: Mapped[str] = mapped_column(String(10), index=True)
    interval_start: Mapped[str] = mapped_column(String(19))
    arrivals: Mapped[int] = mapped_column(Integer)
    agents_required: Mapped[int] = mapped_column(Integer, default=0)
