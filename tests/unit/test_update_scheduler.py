"""
Unit tests: the scheduled update run (PL-222). Auto-apply restarts the API like the
dashboard and app do, so the frame runs the new code; nothing is applied when demo
mode locks updates, auto-apply is off, the frame is up to date or the check fails.
"""

import asyncio
from typing import Any

import pytest

from src.services import update_service


class _Updates:
    """Stand-in for settings.updates."""

    def __init__(self, auto_apply: bool) -> None:
        self.auto_apply = auto_apply


class _Settings:
    """Stand-in for get_settings()."""

    def __init__(self, auto_apply: bool) -> None:
        self.updates = _Updates(auto_apply)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch):
    """Run one scheduled check with a faked check result; returns what was applied and saved."""

    def _run(check: dict[str, Any], auto_apply: bool = True, locked: bool = False,
             apply_ok: bool = True) -> dict[str, list]:
        calls: dict[str, list] = {"restart": [], "pull_only": [], "saved": []}

        async def fake_check() -> dict[str, Any]:
            return check

        async def fake_apply_and_restart(source: str) -> dict[str, Any]:
            calls["restart"].append(source)
            return {"ok": apply_ok, "output": "", "error": None if apply_ok else "git pull failed"}

        async def fake_apply() -> dict[str, Any]:
            calls["pull_only"].append(True)
            return {"success": True, "output": "", "error": None}

        monkeypatch.setattr(update_service, "get_settings", lambda: _Settings(auto_apply))
        monkeypatch.setattr(update_service, "check_for_updates", fake_check)
        monkeypatch.setattr(update_service, "save_check_result", calls["saved"].append)
        monkeypatch.setattr(update_service, "updates_locked", lambda: locked)
        monkeypatch.setattr(update_service, "apply_update_and_restart", fake_apply_and_restart)
        monkeypatch.setattr(update_service, "apply_update", fake_apply)
        asyncio.run(update_service.run_scheduled_check())
        return calls

    return _run


AVAILABLE = {"checked_at": "2026-12-06T03:30:00", "up_to_date": False, "remote_commit": "abc1234", "branch": "main"}


def test_auto_apply_restarts_the_api(run) -> None:
    calls = run(AVAILABLE)
    assert calls["restart"] == ["schedule"]
    assert calls["pull_only"] == []
    assert calls["saved"] == [AVAILABLE]


def test_failed_apply_is_reported_not_raised(run) -> None:
    calls = run(AVAILABLE, apply_ok=False)
    assert calls["restart"] == ["schedule"]


def test_auto_apply_off_only_checks(run) -> None:
    calls = run(AVAILABLE, auto_apply=False)
    assert calls["restart"] == [] and calls["pull_only"] == []
    assert calls["saved"] == [AVAILABLE]


def test_demo_lock_skips_apply(run) -> None:
    calls = run(AVAILABLE, locked=True)
    assert calls["restart"] == [] and calls["pull_only"] == []


def test_up_to_date_applies_nothing(run) -> None:
    calls = run({"checked_at": "2026-12-06T03:30:00", "up_to_date": True})
    assert calls["restart"] == [] and calls["pull_only"] == []


def test_check_error_applies_nothing(run) -> None:
    calls = run({"checked_at": "2026-12-06T03:30:00", "error": "network down"})
    assert calls["restart"] == [] and calls["pull_only"] == []
