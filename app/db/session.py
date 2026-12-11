import os
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.db.models import Base

_engine: Engine | None = None
_factory: sessionmaker | None = None


def _normalize(url: str) -> str:
    # accept plain postgresql:// and use the psycopg3 driver
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def configure(url: str | None = None) -> Engine:
    """(Re)create the engine. Tests call configure('sqlite://') for an in-memory database."""
    global _engine, _factory
    url = _normalize(url or get_settings().database_url)
    kw: dict = {}
    if url.startswith("sqlite"):
        if url in ("sqlite://", "sqlite:///:memory:"):
            kw = {"connect_args": {"check_same_thread": False}, "poolclass": StaticPool}
        else:
            path = url.replace("sqlite:///", "", 1)
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            kw = {"connect_args": {"check_same_thread": False}}
    else:
        kw = {"pool_pre_ping": True}
    _engine = create_engine(url, **kw)
    _factory = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def init_db() -> None:
    eng = _engine or configure()
    Base.metadata.create_all(eng)
    # Confluence now comes from the synced Requirement folder. Drop the earlier page cache and allow-list tables.
    from sqlalchemy import text
    with eng.begin() as c:
        for t in ("allow_rules", "confluence_pages"):
            c.execute(text(f"DROP TABLE IF EXISTS {t}"))


@contextmanager
def session_scope():
    if _factory is None:
        configure()
    assert _factory is not None
    s: Session = _factory()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def db_ok() -> bool:
    try:
        from sqlalchemy import text
        with session_scope() as s:
            s.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False
