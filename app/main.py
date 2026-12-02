"""FastAPI 应用：活动报名接口 + 健康检查。

启动方式见 README；数据库地址只从环境变量 APP_DB_URL 读取。
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from typing import Iterator

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import (
    Base,
    build_engine,
    build_session_factory,
    dispose_engine,
    server_version,
    warm_up,
)
from app.enrollment import ActivityNotFound, EnrollmentService
from app.writer import ActivityMissing, EnrollmentWriter

logger = logging.getLogger("app.enroll")


class EnrollRequest(BaseModel):
    """报名请求体；member_id 由会员空间平台（S3-MINI）登录态签发。"""

    member_id: str = Field(min_length=4, max_length=64, pattern=r"^M\d{6}$")
    arrival_ms: int | None = Field(default=None, ge=0, le=600000)


class EnrollResponse(BaseModel):
    status: str
    member_id: str
    activity_id: str
    waitlist_no: int | None
    enrolled_count: int
    capacity: int
    duplicate: bool
    latency_ms: float


class ActivityResponse(BaseModel):
    id: str
    title: str
    capacity: int
    enrolled_count: int
    waitlist_size: int


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    """应用工厂；测试可注入内存引擎。"""

    resolved = settings or Settings.from_env()
    active_engine = engine or build_engine(resolved)
    # 建表幂等：服务启动前即可建好，测试里不必先进入 lifespan 就能直接调服务对象
    Base.metadata.create_all(active_engine)
    factory = build_session_factory(active_engine)
    service = EnrollmentService(active_engine, factory)
    # 路由层用短事务写入器：一条条件更新完成抢名额，行锁只在语句内持有
    # 压测时可直接复用注入的引擎，避免同一进程里再开一个连接池
    writer = EnrollmentWriter(resolved, engine=active_engine)

    def get_session() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # 冷启动就把连接池填满：并发涌进来的第一批请求不必各自承担建连代价
        warm = warm_up(active_engine, resolved.db_pool_size)
        logger.info("连接池预热完成：%s 条连接", warm)
        yield
        writer.close()
        if engine is None:
            dispose_engine(active_engine)

    app = FastAPI(title="会员空间平台 · 活动报名", version="1.0.0", lifespan=lifespan)
    app.state.settings = resolved
    app.state.engine = active_engine
    app.state.enrollment_service = service
    app.state.enrollment_writer = writer

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "database": server_version(active_engine)}

    @app.get("/api/activities/{activity_id}", response_model=ActivityResponse)
    def read_activity(activity_id: str, session: Session = Depends(get_session)) -> ActivityResponse:
        from sqlalchemy import func, select

        from app.models import Activity, Enrollment

        activity = session.get(Activity, activity_id)
        if activity is None or activity.deleted_at is not None:
            raise HTTPException(status_code=404, detail="活动不存在")
        waitlist_size = session.scalar(
            select(func.count()).select_from(Enrollment).where(
                Enrollment.activity_id == activity_id,
                Enrollment.status == "waitlisted",
            )
        )
        return ActivityResponse(
            id=activity.id,
            title=activity.title,
            capacity=activity.capacity,
            enrolled_count=activity.enrolled_count,
            waitlist_size=int(waitlist_size or 0),
        )

    @app.post("/api/activities/{activity_id}/enroll", response_model=EnrollResponse)
    def enroll(
        activity_id: str,
        payload: EnrollRequest,
        request: Request,
    ) -> EnrollResponse | JSONResponse:
        started = time.perf_counter()
        try:
            written = writer.enroll(activity_id, payload.member_id, payload.arrival_ms)
        except (ActivityMissing, ActivityNotFound):
            raise HTTPException(status_code=404, detail="活动不存在") from None
        except Exception as exc:  # noqa: BLE001 - 统一转 5xx，由压测按错误率统计
            # 异常原文只写进服务端日志，响应里不回显连接串等细节
            logger.exception("报名失败：%s", exc.__class__.__name__)
            raise HTTPException(status_code=503, detail="报名服务暂时不可用") from None
        response = EnrollResponse(
            status=written.status,
            member_id=written.member_id,
            activity_id=activity_id,
            waitlist_no=written.waitlist_no,
            enrolled_count=written.enrolled_count,
            capacity=written.capacity,
            duplicate=written.duplicate,
            # 只算到拿到写入结果为止：入参校验、JSON 编码与回写不计入接口处理耗时
            latency_ms=written.latency_ms,
        )
        headers = {"X-Server-Latency-Ms": f"{written.latency_ms:.2f}"}
        _ = request
        return JSONResponse(content=response.model_dump(), headers=headers)

    return app


app = create_app()
