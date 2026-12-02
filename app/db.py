"""数据库引擎与会话工厂。

SQLite 主路径：WAL 日志 + 排他写事务（BEGIN IMMEDIATE），写操作全程串行，读到的一定是已提交数据；
PostgreSQL 走默认 READ COMMITTED，靠条件更新与行锁保证原子性。
"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import Settings, is_sqlite


class Base(DeclarativeBase):
    """SQLAlchemy 2 声明式基类。"""


def _prepare_sqlite_path(url: str) -> None:
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return
    raw = url[len(prefix):]
    if not raw or raw.startswith(":memory:"):
        return
    path = Path(raw)
    if not path.is_absolute():
        path = Path(os.getcwd()) / path
    path.parent.mkdir(parents=True, exist_ok=True)


def build_engine(settings: Settings) -> Engine:
    """按配置构建引擎；SQLite 分支挂连接级 PRAGMA。"""

    if not is_sqlite(settings.db_url):
        return create_engine(settings.db_url, echo=settings.sql_echo, pool_pre_ping=True)

    _prepare_sqlite_path(settings.db_url)
    engine = create_engine(
        settings.db_url,
        echo=settings.sql_echo,
        # isolation_level=None 让 SQLAlchemy 不自己开事务，由 enroll 显式发 BEGIN IMMEDIATE
        connect_args={"check_same_thread": False, "timeout": 10, "isolation_level": None},
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record) -> None:  # pragma: no cover - 连接钩子
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout = {settings.sqlite_busy_timeout_ms}")
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.execute(f"PRAGMA cache_size = -{settings.sqlite_cache_kib}")
        cursor.execute("PRAGMA synchronous = NORMAL")
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    return engine


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def dispose_engine(engine: Engine) -> None:
    engine.dispose()
