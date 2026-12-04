"""
Unit tests: "Move albums to new layout" (Phase B, PL-218). Uses the frame
registry tests' fake cloud; folder moves are applied to it.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services import frame_registry as reg
from src.services import layout_move_service as lms
from src.services.source_manager import PhotoSource
from src.services.sync_service import sync_service
from src.utils.rclone import RcloneResult
from tests.unit.test_frame_registry import TK, _cloud_doc, cloud  # noqa: F401 (fixture)

FRAME = "kfr:WanderWall/tkframe"


def _path(spec):
    return spec.split(":", 1)[1]


@pytest.fixture
def frame(cloud, monkeypatch):  # noqa: F811
    """tkframe with its folder WanderWall/tkframe; albums at the top: KFR_trip, kfr_mnbframe, LVRK."""
    state = SimpleNamespace(moves=[], fail_on=set())
    monkeypatch.setattr(reg, "_koofr_user_sync", lambda remote: cloud.user)
    monkeypatch.setattr(lms, "JOURNAL_PATH", cloud.tmp / "layout_move.yaml")

    def where(path):
        """(container list, name) for a folder path: top level in dirs, WanderWall/<f>/<a> in subdirs."""
        if "/" not in path:
            return cloud.dirs, path
        parent, name = path.rsplit("/", 1)
        return cloud.subdirs.setdefault(f"kfr:{parent}", []), name

    async def move(src, dest):
        state.moves.append((_path(src), _path(dest)))
        if _path(src) in state.fail_on:
            return RcloneResult(success=False, error="network down")
        src_list, src_name = where(_path(src))
        dest_list, dest_name = where(_path(dest))
        if src_name not in src_list or dest_name in dest_list:
            return RcloneResult(success=False, error="not found or exists")
        src_list.remove(src_name)
        dest_list.append(dest_name)
        return RcloneResult(success=True)

    monkeypatch.setattr(lms, "rclone_move_dir", move)
    sources = [
        PhotoSource(id="trip", name="Trip", local_path=str(cloud.tmp / "trip"), rclone_remote="kfr:KFR_trip"),
        PhotoSource(id="mnb", name="Mnb", local_path=str(cloud.tmp / "mnb"), rclone_remote="kfr:kfr_mnbframe"),
        PhotoSource(id="lvrk", name="Lvrk", local_path=str(cloud.tmp / "lvrk"), rclone_remote="kfr:LVRK"),
        PhotoSource(id="new", name="New", local_path=str(cloud.tmp / "new"), rclone_remote="kfr:WanderWall/tkframe/KFR_new"),
        PhotoSource(id="other", name="Other", local_path=str(cloud.tmp / "other"), rclone_remote="old:KFR_other"),
    ]
    cloud.manager._save_sources(sources)
    cloud.dirs += ["KFR_trip", "kfr_mnbframe", "LVRK"]
    cloud.subdirs[FRAME] = ["KFR_new"]
    assert asyncio.run(reg.push()) is True
    assert reg.local_doc()["frame_folder"] == "tkframe"
    cloud.state = state
    return cloud


def _remotes(frame):
    return {s.id: s.rclone_remote for s in frame.manager.list_sources()}


async def _run_and_wait():
    """start(), with the automatic rollback timer left armed (cancelled by the test's loop ending)."""
    result = await lms.start()
    lms._cancel_timer()
    return result


def test_preview_lists_top_level_albums_with_kfr_names(frame):
    view = asyncio.run(lms.preview())
    assert view["available"] is True and view["frame_folder"] == "tkframe"
    assert [(a["from"], a["to"]) for a in view["albums"]] == [
        ("kfr_mnbframe", "WanderWall/tkframe/KFR_mnbframe"),
        ("KFR_trip", "WanderWall/tkframe/KFR_trip"),
        ("LVRK", "WanderWall/tkframe/KFR_LVRK"),
    ]
    assert view["albums"][2]["names"] == ["Lvrk"]


def test_target_taken_gets_a_free_name(frame):
    frame.subdirs[FRAME].append("KFR_trip")
    view = asyncio.run(lms.preview())
    assert ("KFR_trip", "WanderWall/tkframe/KFR_trip_2") in [(a["from"], a["to"]) for a in view["albums"]]


def test_move_then_confirm(frame):
    journal = asyncio.run(_run_and_wait())
    assert journal["state"] == "waiting" and journal["error"] is None
    assert [a["status"] for a in journal["albums"]] == ["moved"] * 3
    assert _remotes(frame) == {
        "trip": "kfr:WanderWall/tkframe/KFR_trip", "mnb": "kfr:WanderWall/tkframe/KFR_mnbframe",
        "lvrk": "kfr:WanderWall/tkframe/KFR_LVRK", "new": "kfr:WanderWall/tkframe/KFR_new", "other": "old:KFR_other",
    }
    assert sorted(frame.subdirs[FRAME]) == ["KFR_LVRK", "KFR_mnbframe", "KFR_new", "KFR_trip"]
    # Local photos untouched: local paths unchanged
    assert {s.id: s.local_path for s in frame.manager.list_sources()}["lvrk"] == str(frame.tmp / "lvrk")
    record = _cloud_doc(frame, TK)
    assert {a["folder"] for a in record["albums"]} >= {
        "WanderWall/tkframe/KFR_trip", "WanderWall/tkframe/KFR_mnbframe", "WanderWall/tkframe/KFR_LVRK"}
    assert not {"KFR_trip", "kfr_mnbframe", "LVRK"} & {a["folder"] for a in record["albums"]}
    assert lms.is_open() and sync_service._is_syncing is False
    assert list(frame.tmp.glob("sources.yaml.before-layout-move-*"))
    assert asyncio.run(lms.confirm())["state"] == "confirmed"
    assert not lms.is_open()
    with pytest.raises(lms.LayoutMoveError):
        asyncio.run(lms.undo())
    view = asyncio.run(lms.preview())
    assert view["available"] is False and "already in" in view["reason"]


def test_undo_moves_everything_back(frame):
    before = _remotes(frame)
    asyncio.run(_run_and_wait())
    journal = asyncio.run(lms.undo())
    assert journal["state"] == "rolled_back"
    assert [a["status"] for a in journal["albums"]] == ["undone"] * 3
    assert _remotes(frame) == before
    assert sorted(frame.subdirs[FRAME]) == ["KFR_new"]
    assert {"KFR_trip", "kfr_mnbframe", "LVRK"} <= set(frame.dirs)
    assert {a["folder"] for a in _cloud_doc(frame, TK)["albums"]} >= {"KFR_trip", "kfr_mnbframe", "LVRK"}


def test_stops_at_the_first_failure(frame):
    frame.state.fail_on = {"KFR_trip"}
    journal = asyncio.run(_run_and_wait())
    assert journal["state"] == "waiting" and "KFR_trip" in journal["error"]
    assert [a["status"] for a in journal["albums"]] == ["moved", "failed", "not_moved"]
    assert _remotes(frame)["trip"] == "kfr:KFR_trip" and _remotes(frame)["lvrk"] == "kfr:LVRK"
    assert asyncio.run(lms.undo())["state"] == "rolled_back"
    assert _remotes(frame)["mnb"] == "kfr:kfr_mnbframe"


def test_not_confirmed_in_time_rolls_back(frame, monkeypatch):
    monkeypatch.setattr(lms, "ROLLBACK_MINUTES", 0)

    async def run():
        await lms.start()
        await asyncio.wait_for(lms._timer, 5)
    asyncio.run(run())
    journal = lms.load()
    assert journal["state"] == "rolled_back" and "not confirmed" in journal["rollback_reason"]
    assert _remotes(frame)["trip"] == "kfr:KFR_trip"


@pytest.mark.parametrize("state,deadline_minutes,expected", [
    ("running", 10, "rolled_back"),       # cut short mid-run: back at once
    ("waiting", -1, "rolled_back"),       # restarted, deadline passed
    ("waiting", 10, "waiting"),           # restarted inside the window: timer re-armed
])
def test_restart_settles_the_move(frame, state, deadline_minutes, expected):
    asyncio.run(_run_and_wait())
    doc = lms.load()
    doc["state"] = state
    doc["deadline"] = (datetime.now(timezone.utc) + timedelta(minutes=deadline_minutes)).isoformat()
    if state == "running":
        doc["albums"][2]["status"] = "moving"  # its move had happened; the journal hadn't caught up
    lms._save(doc)

    async def run():
        result = await lms.settle_at_start()
        lms._cancel_timer()
        return result
    assert asyncio.run(run()) == expected
    if expected == "rolled_back":
        assert _remotes(frame)["lvrk"] == "kfr:LVRK" and "LVRK" in frame.dirs
    else:
        assert _remotes(frame)["lvrk"] == "kfr:WanderWall/tkframe/KFR_LVRK"


def test_moving_album_that_never_moved_is_left_alone(frame):
    asyncio.run(_run_and_wait())
    asyncio.run(lms.undo())
    doc = lms.load()
    doc.update(state="running")
    doc["albums"][0]["status"] = "moving"  # crashed before Koofr moved it
    lms._save(doc)
    frame.state.moves.clear()
    asyncio.run(lms.settle_at_start())
    assert frame.state.moves == [] and lms.load()["albums"][0]["status"] == "undone"


def test_cant_start_twice_or_without_a_frame_folder(frame, monkeypatch):
    asyncio.run(_run_and_wait())
    with pytest.raises(lms.LayoutMoveError, match="already"):
        asyncio.run(lms.begin())
    asyncio.run(lms.undo())
    monkeypatch.setattr(reg, "frame_folder_for_new_albums", lambda remote: None)
    with pytest.raises(lms.LayoutMoveError, match="no folder"):
        asyncio.run(lms.begin())


def test_frame_rename_waits_for_the_move(frame, monkeypatch):
    from src.services import frame_folder_service as ffs
    monkeypatch.setattr(ffs, "get_settings", lambda: SimpleNamespace(frame=SimpleNamespace(name="Kitchen")))
    asyncio.run(_run_and_wait())
    result = asyncio.run(ffs.rename_to_frame_name())
    assert result["moved"] is False and "Confirm" in result["reason"]


def test_dashboard_routes(frame):
    from fastapi.testclient import TestClient
    from src.api.app import app
    client = TestClient(app, client=("192.168.102.100", 50000))  # LAN-only routes
    data = client.get("/api/albums/layout-move").json()
    assert data["ok"] and data["available"] and len(data["albums"]) == 3
    assert client.post("/api/albums/layout-move/confirm").json() == {
        "ok": False, "error": "No move is waiting for Confirm."}
