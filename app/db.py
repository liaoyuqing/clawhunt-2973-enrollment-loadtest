"""数据库引擎与会话工厂。

SQLite 主路径：WAL 日志 + 排他写事务（BEGIN IMMEDIATE），写操作全程串行，读到的一定是已提交数据；
PostgreSQL 16 走默认 READ COMMITTED，靠条件更新与行锁保证原子性（验收路径）；
SQLite 分支为无外部依赖的本地兜底，用 WAL + BEGIN IMMEDIATE 串行化写者。
"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import Settings, is_sqlite

# 预热连接时只发一条不碰任何表的语句，确认链路可用且完成会话初始化
WARMUP_SQL = text("SELECT 1")


def server_version(engine: Engine) -> str:
    """返回数据库版本串的一行摘要：PostgreSQL 取 version() 的首段，SQLite 取库版本号。"""
    from sqlalchemy import text

    with engine.connect() as conn:
        if str(engine.url).startswith("sqlite"):
            return f"SQLite {conn.execute(text('select sqlite_version()')).scalar_one()}"
        raw = str(conn.execute(text("select version()")).scalar_one())
    # 形如 "PostgreSQL 16.16 on x86_64-pc-linux-gnu ..."，只保留主机平台之前的一段
    return raw.split(" on ")[0].strip()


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
        # 连接池要容得下并发请求：每连接一个数据库会话，连接超时用于隧道/网络抖动时快速失败
        return create_engine(
            settings.db_url,
            echo=settings.sql_echo,
            pool_pre_ping=True,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_timeout=30,
            connect_args={"connect_timeout": settings.db_connect_timeout_s},
        )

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


def warm_up(engine: Engine, count: int) -> int:
    """按顺序打开并归还连接池里的前 count 个连接。

    连接池是惰性建连的，并发请求同时到达时每个请求都要先建一条数据库连接；
    冷启动建连的代价远高于复用连接，所以压测开始前先把池子填满。
    返回实际预热到的连接数（连接池上限小于 count 时就地生效）。
    """
    opened: list[object] = []
    try:
        for _ in range(max(0, count)):
            conn = engine.connect()
            conn.execute(WARMUP_SQL).first()
            conn.commit()
            opened.append(conn)
    except Exception:  # noqa: BLE001 - 预热失败不阻断启动，真实请求会再报一次
        pass
    finally:
        for conn in opened:
            conn.close()
    return len(opened)


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def dispose_engine(engine: Engine) -> None:
    engine.dispose()
