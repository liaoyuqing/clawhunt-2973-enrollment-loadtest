"""测试夹具：默认每个用例一个临时 SQLite 库，互不干扰。

设置环境变量 APP_TEST_DB_URL 即整体切到该库（验收时指向 PostgreSQL 16）：
每个用例在独立 schema 里建表，用完 DROP SCHEMA 级联清掉，不动库里的其它对象。
"""

from __future__ import annotations

import sys
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import Base, build_engine, build_session_factory  # noqa: E402
from app.enrollment import EnrollmentService  # noqa: E402


def _external_db_url() -> str:
    """验收用的外部库：只认 APP_TEST_DB_URL（与运行期的 APP_DB_URL 分开，避免压测库被单测改写）。"""
    return os.getenv("APP_TEST_DB_URL", "").strip()


@pytest.fixture()
def settings(tmp_path: Path, request: pytest.FixtureRequest) -> Settings:
    external = _external_db_url()
    if external:
        return _external_settings(external, request)
    return Settings(
        db_url=f"sqlite:///{(tmp_path / 'test.sqlite3').as_posix()}",
        default_capacity=50,
        sqlite_busy_timeout_ms=10000,
        sqlite_cache_kib=2048,
        sql_echo=False,
    )


def _external_settings(url: str, request: pytest.FixtureRequest) -> Settings:
    """在外部库上为单个用例开一个独占 schema，并把 search_path 钉在它上面。"""
    schema = "t_" + uuid.uuid4().hex[:12]
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    sep = "&" if "?" in url else "?"

    def _cleanup() -> None:
        with admin.connect() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        admin.dispose()

    request.addfinalizer(_cleanup)
    return Settings(
        db_url=f"{url}{sep}options=-csearch_path%3D{schema}",
        default_capacity=50,
        sqlite_busy_timeout_ms=10000,
        sqlite_cache_kib=2048,
        sql_echo=False,
    )


@pytest.fixture()
def engine(settings: Settings):
    eng = build_engine(settings)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def service(engine) -> EnrollmentService:
    return EnrollmentService(engine, build_session_factory(engine))


@pytest.fixture()
def factory(engine):
    return build_session_factory(engine)
