"""Database engine and session factory (SQLAlchemy 2.0, psycopg 3 driver)."""
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,  # drop dead connections after a DB restart instead of failing a request
    pool_size=10,
    max_overflow=10,
    connect_args={"connect_timeout": 3},
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """FastAPI dependency for read-only endpoints. Writes use SessionLocal.begin() in services."""
    with SessionLocal() as session:
        yield session
