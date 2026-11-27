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
