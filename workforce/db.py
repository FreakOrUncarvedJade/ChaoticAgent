from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from workforce.config import get_workforce_settings


class Base(DeclarativeBase):
    pass


async def init_db(engine: AsyncEngine) -> None:
    from workforce import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_columns)


def _ensure_columns(sync_conn) -> None:
    """为已存在的表补齐新增列（create_all 不会修改既有表结构）。"""
    from sqlalchemy import inspect, text

    for column, ddl in (
        ("auto_schedule_enabled", "BOOLEAN NOT NULL DEFAULT FALSE"),
        ("schedule_lead_days", "INTEGER NOT NULL DEFAULT 3"),
    ):
        columns = {col["name"] for col in inspect(sync_conn).get_columns("teams")}
        if column not in columns:
            sync_conn.execute(text(f"ALTER TABLE teams ADD COLUMN {column} {ddl}"))


def make_engine(url: str | None = None) -> AsyncEngine:
    return create_async_engine(url or get_workforce_settings().workforce_database_url, pool_pre_ping=True)


_engine: AsyncEngine | None = None
_maker: async_sessionmaker[AsyncSession] | None = None


async def get_session() -> AsyncIterator[AsyncSession]:
    global _engine, _maker
    if _engine is None:
        _engine = make_engine()
        _maker = async_sessionmaker(_engine, expire_on_commit=False)
        await init_db(_engine)
    assert _maker is not None
    async with _maker() as session:
        yield session
