from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.desktop_service import attach_lifecycle, has_running_jobs


def make_service(busy=False):
    app = FastAPI()
    server = SimpleNamespace(should_exit=False)
    state = {"busy": busy, "writes": 0}

    @app.post("/api/test-work")
    def test_work():
        state["writes"] += 1
        return {"ok": True}

    attach_lifecycle(app, server, "secret-token", busy_checker=lambda: state["busy"])
    return app, server, state


@pytest.mark.parametrize("token", ["", " ", "\t"])
def test_empty_token_cannot_enable_service(token):
    with pytest.raises(ValueError, match="must not be empty"):
        attach_lifecycle(FastAPI(), SimpleNamespace(should_exit=False), token)


@pytest.mark.parametrize("headers", [{}, {"X-Yingyi-Desktop-Token": "wrong"}])
def test_controls_reject_missing_or_wrong_token(headers):
    app, server, _ = make_service()
    with TestClient(app) as client:
        assert client.get("/api/desktop/status", headers=headers).status_code == 403
        assert client.post("/api/desktop/shutdown", headers=headers).status_code == 403
        assert not server.should_exit


def test_status_reports_owner_and_current_busy_state():
    app, server, state = make_service()
    headers = {"X-Yingyi-Desktop-Token": "secret-token"}
    with TestClient(app) as client:
        assert client.get("/api/desktop/status", headers=headers).json() == {
            "owned": True, "busy": False, "pid": os.getpid(),
        }
        state["busy"] = True
        assert client.get("/api/desktop/status", headers=headers).json()["busy"] is True
        assert not server.should_exit


def test_busy_project_prevents_shutdown_and_allows_work_to_continue():
    app, server, state = make_service(busy=True)
    with TestClient(app) as client:
        response = client.post("/api/desktop/shutdown",
                               headers={"X-Yingyi-Desktop-Token": "secret-token"})
        assert response.status_code == 409
        assert not server.should_exit
        assert client.post("/api/test-work").status_code == 200
        assert state["writes"] == 1


def test_shutdown_acknowledges_and_stops_only_the_owned_server():
    app, server, state = make_service()
    unrelated = SimpleNamespace(should_exit=False)
    with TestClient(app) as client:
        response = client.post("/api/desktop/shutdown",
                               headers={"X-Yingyi-Desktop-Token": "secret-token"})
        assert response.status_code == 200
        assert response.json() == {"ok": True, "shutting_down": True}
        assert server.should_exit
        assert not unrelated.should_exit
        assert client.post("/api/test-work").status_code == 503
        assert state["writes"] == 0


def test_busy_checker_reads_job_status_not_previous_completion(monkeypatch):
    from app import store

    monkeypatch.setattr(store, "_iter_summaries", lambda: iter([{"job": {"status": "completed"}},
                                                               {"job": {"status": "failed"}}]))
    assert not has_running_jobs()

    def first_running():
        yield {"job": {"status": "running"}}
        pytest.fail("Desktop status should stop after the first running project.")

    monkeypatch.setattr(store, "_iter_summaries", first_running)
    assert has_running_jobs()


def test_lifecycle_cannot_be_attached_twice():
    app, server, _ = make_service()
    with pytest.raises(ValueError, match="already been attached"):
        attach_lifecycle(app, server, "different-token")
