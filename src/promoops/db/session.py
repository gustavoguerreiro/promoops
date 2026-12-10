"""Async engine and session factory."""

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


def create_engine(database_url: str, *, statement_timeout_ms: int = 2000, pool_size: int = 5) -> AsyncEngine:
    return create_async_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=pool_size,
        pool_pre_ping=True,
        # Exceptions and logs never carry bound parameters (questions, answers, payloads) (review R3-07).
        hide_parameters=True,
        # Fail fast when the pool is exhausted instead of SQLAlchemy's 30 s default (review F-05).
        pool_timeout=5,
        # A server-side statement timeout bounds every query, including ones we did not anticipate.
        connect_args={"server_settings": {"statement_timeout": str(statement_timeout_ms)}},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
