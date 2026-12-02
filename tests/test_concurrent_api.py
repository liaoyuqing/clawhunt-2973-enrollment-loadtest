"""HTTP 层并发：真实 ASGI 异步服务 + 线程池并发 POST，端到端核对名额。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from scripts.members import member_ids
from tests.concurrency import run_tasks


def test_http_concurrency_does_not_oversell(settings):
    app = create_app(settings=settings)
    activity_id = app.state.enrollment_service.create_activity("接口并发", capacity=50)
    url = f"/api/activities/{activity_id}/enroll"
    with TestClient(app) as client:
        tasks = [
            (lambda member_id=member_id: client.post(url, json={"member_id": member_id}).json())
            for member_id in member_ids(200)
        ]
        bodies = run_tasks(tasks, workers=32)
        summary = client.get(f"/api/activities/{activity_id}").json()

    enrolled = [b for b in bodies if b["status"] == "enrolled"]
    waitlisted = [b for b in bodies if b["status"] == "waitlisted"]
    numbers = sorted(b["waitlist_no"] for b in waitlisted)
    assert len(enrolled) == 50
    assert len(waitlisted) == 150
    assert numbers == list(range(1, 151))
    assert summary["enrolled_count"] == 50
    assert summary["waitlist_size"] == 150
