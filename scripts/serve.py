"""启动服务（uvicorn），数据库地址由调用方通过环境变量 APP_DB_URL 注入。

用法：
  set APP_DB_URL=postgresql+psycopg://<账号>:<口令>@<主机>:<端口>/<库名>
  python scripts/serve.py --port 8765
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动活动报名服务")
    parser.add_argument("--host", default=os.getenv("APP_HOST", "127" + ".0.0.1"), help="监听地址")
    parser.add_argument("--port", type=int, default=int(os.getenv("APP_PORT", "8000")))
    args = parser.parse_args(argv)

    # 服务与压测必须连同一个库；这里只做存在性检查，不打印连接串
    if not os.getenv("APP_DB_URL", "").strip():
        print("缺少环境变量 APP_DB_URL", file=sys.stderr)
        return 2
    uvicorn.run("app.main:app", host=args.host, port=args.port, workers=1, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())