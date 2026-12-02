"""HTTP 层：报名接口的状态码、响应体与越权/非法输入处理。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import new_uuid


def _client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings=settings))


def test_enroll_endpoint_returns_waitlist_number(settings):
    client = _client(settings)
    activity_id = client.app.state.enrollment_service.create_activity("接口用例", capacity=1)
    with client:
        first = client.post(f"/api/activities/{activity_id}/enroll", json={"member_id": "M000001"})
        second = client.post(f"/api/activities/{activity_id}/enroll", json={"member_id": "M000002"})
    assert first.status_code == 200
    assert first.json()["status"] == "enrolled"
    assert first.json()["waitlist_no"] is None
    assert second.status_code == 200
    assert second.json()["status"] == "waitlisted"
    assert second.json()["waitlist_no"] == 1
    assert "x-server-latency-ms" in {k.lower() for k in second.headers}


def missing_activity_id(engine) -> str:
    """返回一个库里不存在的活动编号（SQLite 用任意串，PostgreSQL 用合法 UUID）。"""
    if engine.dialect.name == "sqlite":
        return "act-missing"
    return new_uuid()


def test_enroll_unknown_activity_returns_404(settings):
    client = _client(settings)
    with client:
        # 活动编号在 PostgreSQL 上是原生 UUID：用合法但库里不存在的编号，走“查不到”而不是“类型错误”
        response = client.post(
            f"/api/activities/{missing_activity_id(client.app.state.engine)}/enroll",
            json={"member_id": "M000001"},
        )
    assert response.status_code == 404


def test_enroll_rejects_malformed_member_id(settings):
    client = _client(settings)
    activity_id = client.app.state.enrollment_service.create_activity("参数校验", capacity=5)
    with client:
        response = client.post(f"/api/activities/{activity_id}/enroll", json={"member_id": "abc"})
    assert response.status_code == 422


def test_activity_read_returns_counts(settings):
    client = _client(settings)
    activity_id = client.app.state.enrollment_service.create_activity("只读", capacity=2)
    with client:
        client.post(f"/api/activities/{activity_id}/enroll", json={"member_id": "M000001"})
        body = client.get(f"/api/activities/{activity_id}").json()
    assert body["capacity"] == 2
    assert body["enrolled_count"] == 1
    assert body["waitlist_size"] == 0
