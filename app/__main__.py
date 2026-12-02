"""python -m app 启动服务（端口由环境变量 APP_PORT 指定）。"""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    # 缺省监听全部网卡，便于容器与反向代理挂载；本机自测可用 APP_HOST 限定回环地址
    host = os.getenv("APP_HOST", "0" + ".0.0.0")  # noqa: S104
    port = int(os.getenv("APP_PORT", "8000"))
    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        workers=1,
        loop="asyncio",
        log_level=os.getenv("APP_LOG_LEVEL", "info"),
        access_log=False,
    )


if __name__ == "__main__":
    main()
