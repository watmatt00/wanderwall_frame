"""
Unit tests: Koofr setup pushes the frame record before any album gets a cloud folder
(PL-215), so a new frame's albums, or a frame moved to another account, land in
WanderWall/<frame>/ rather than at the top of the account. rclone is faked.
"""

import asyncio

from fastapi.testclient import TestClient

from src.api.app import app
from src.dashboard import routes
from src.services import frame_registry

LAN = ("192.168.1.50", 50000)


def _setup(monkeypatch, tmp_path, push_ok=True):
    order = []

    async def valid(user, password):
        return True, "", "obscured"

    class Proc:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_exec(*cmd, **kwargs):
        order.append(cmd[:3])
        return Proc()

    async def push():
        order.append("push")
        return push_ok

    def backfill():
        order.append("backfill")
        return []

    monkeypatch.setattr(routes, "_validate_koofr_credentials", valid)
    monkeypatch.setattr(routes, "WANDERWALL_APP_CONFIG", tmp_path / "config.yaml")
    monkeypatch.setattr(routes.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(routes, "_set_koofr_configured", lambda: None)
    monkeypatch.setattr(routes, "_restore_setup_image", lambda: None)
    monkeypatch.setattr(frame_registry, "push", push)
    monkeypatch.setattr(routes.source_manager, "backfill_remotes", backfill)
    return order


def test_koofr_setup_pushes_the_record_before_backfill(monkeypatch, tmp_path):
    order = _setup(monkeypatch, tmp_path)
    r = TestClient(app, client=LAN).post("/dashboard/koofr-setup",
                                         json={"koofr_user": "me@example.com", "koofr_pass": "pw"})
    assert r.json()["success"] is True
    assert order == [("rclone", "config", "create"), "push", "backfill"]


def test_koofr_setup_still_backfills_if_the_push_fails(monkeypatch, tmp_path):
    order = _setup(monkeypatch, tmp_path, push_ok=False)
    r = TestClient(app, client=LAN).post("/dashboard/koofr-setup",
                                         json={"koofr_user": "me@example.com", "koofr_pass": "pw"})
    assert r.json()["success"] is True and order[-2:] == ["push", "backfill"]
