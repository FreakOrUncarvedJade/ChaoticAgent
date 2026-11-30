from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from common.config import get_settings


class Base(DeclarativeBase):
    pass


def make_engine(url: str | None = None) -> AsyncEngine:
    return create_async_engine(url or get_settings().database_url, pool_pre_ping=True)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_db(engine: AsyncEngine) -> None:
    from common import models  # noqa: F401  确保表已注册

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_columns)


def _ensure_columns(sync_conn) -> None:
    """为已存在的表补齐新增列（create_all 不会修改既有表结构）。"""
    from sqlalchemy import inspect, text

    inspector = inspect(sync_conn)
    user_columns = {col["name"] for col in inspector.get_columns("users")}
    if "must_change_password" not in user_columns:
        sync_conn.execute(
            text("ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT FALSE")
        )
    session_columns = {col["name"] for col in inspector.get_columns("schedule_sessions")}
    if "team_id" not in session_columns:
        sync_conn.execute(text("ALTER TABLE schedule_sessions ADD COLUMN team_id VARCHAR(40)"))
    if "edited_solution" not in session_columns:
        sync_conn.execute(text("ALTER TABLE schedule_sessions ADD COLUMN edited_solution JSON"))
    index_names = {idx["name"] for idx in inspect(sync_conn).get_indexes("schedule_sessions")}
    if "ix_schedule_sessions_team_id" not in index_names:
        sync_conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_schedule_sessions_team_id ON schedule_sessions (team_id)")
        )


_engine: AsyncEngine | None = None
_maker: async_sessionmaker[AsyncSession] | None = None


async def get_session() -> AsyncIterator[AsyncSession]:
    global _engine, _maker
    if _engine is None:
        _engine = make_engine()
        _maker = make_sessionmaker(_engine)
        await init_db(_engine)
    assert _maker is not None
    async with _maker() as session:
        yield session
