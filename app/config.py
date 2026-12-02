"""运行配置：全部从环境变量读取，缺省值只用于本机跑通。"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """服务运行参数。"""

    db_url: str
    default_capacity: int
    sqlite_busy_timeout_ms: int
    sqlite_cache_kib: int
    sql_echo: bool
    db_connect_timeout_s: int = 10
    db_pool_size: int = 32
    db_max_overflow: int = 32

    @classmethod
    def from_env(cls) -> "Settings":
        raw_echo = os.getenv("APP_SQL_ECHO", "0").strip().lower()
        return cls(
            db_url=os.getenv("APP_DB_URL", "sqlite:///./data/member_hub.sqlite3").strip(),
            default_capacity=int(os.getenv("APP_DEFAULT_CAPACITY", "50")),
            sqlite_busy_timeout_ms=int(os.getenv("APP_SQLITE_BUSY_TIMEOUT_MS", "5000")),
            sqlite_cache_kib=int(os.getenv("APP_SQLITE_CACHE_KIB", "2048")),
            sql_echo=raw_echo in {"1", "true", "yes"},
            db_connect_timeout_s=int(os.getenv("APP_DB_CONNECT_TIMEOUT_S", "10")),
            db_pool_size=int(os.getenv("APP_DB_POOL_SIZE", "32")),
            db_max_overflow=int(os.getenv("APP_DB_MAX_OVERFLOW", "32")),
        )


def is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")
