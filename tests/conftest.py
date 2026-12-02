"""测试夹具：每个用例一个独立的临时 SQLite 库，互不干扰。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import Base, build_engine, build_session_factory  # noqa: E402
from app.enrollment import EnrollmentService  # noqa: E402


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        db_url=f"sqlite:///{(tmp_path / 'test.sqlite3').as_posix()}",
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
