"""
Unit tests: the frame's Koofr folder follows a frame rename (PL-217). Uses the
frame registry tests' fake cloud; folder moves are applied to it.
"""

import asyncio
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from src.api.app import app
from src.api.dependencies import require_admin
from src.services import frame_folder_service as ffs
from src.services import frame_registry as reg
from src.services.source_manager import PhotoSource
from src.services.sync_service import sync_service
from src.utils.rclone import RcloneResult
from tests.unit.test_frame_registry import TK, _cloud_doc, _record_key, cloud  # noqa: F401 (fixture)


@pytest.fixture
def frame(cloud, monkeypatch):  # noqa: F811
    """tkframe with its record in WanderWall/tkframe and two albums inside it; renamed to `name`."""
    state = SimpleNamespace(name="tkframe", moves=[], move_ok=True, fail_move_back=False)
    monkeypatch.setattr(ffs, "get_settings", lambda: SimpleNamespace(frame=SimpleNamespace(name=state.name)))
    monkeypatch.setattr(reg, "get_settings", lambda: SimpleNamespace(frame=SimpleNamespace(name=state.name)))

    async def move(src, dest):
        state.moves.append((src, dest))
        if not state.move_ok or (state.fail_move_back and len(state.moves) > 1):
            return RcloneResult(success=False, error="network down")
        old, new = src + "/", dest + "/"
        for key in [k for k in cloud.files if k.startswith(old)]:
            cloud.files[new + key[len(old):]] = cloud.files.pop(key)
        for key in [k for k in cloud.subdirs if k == src or k.startswith(old)]:
            cloud.subdirs[dest + key[len(src):]] = cloud.subdirs.pop(key)
        return RcloneResult(success=True)

    monkeypatch.setattr(ffs, "rclone_move_dir", move)
    cloud.manager._save_sources([
        PhotoSource(id="trip", name="Trip", local_path=str(cloud.tmp / "trip"), rclone_remote="kfr:WanderWall/tkframe/KFR_trip"),
        PhotoSource(id="old", name="Old", local_path=str(cloud.tmp / "old"), rclone_remote="kfr:KFR_old"),
    ])
    cloud.subdirs["kfr:WanderWall/tkframe"] = ["KFR_trip"]
    assert asyncio.run(reg.push()) is True
    assert _record_key(cloud, TK) == "kfr:WanderWall/tkframe/.frame.yaml"
    cloud.state = state
    return cloud


def _remotes(frame):
    return {s.id: s.rclone_remote for s in frame.manager.list_sources()}


def test_rename_moves_the_folder_and_repoints_everything(frame):
    frame.state.name = "Kitchen Frame"
    result = asyncio.run(ffs.rename_to_frame_name())
    assert result == {"moved": True, "folder": "Kitchen_Frame", "from": "tkframe", "to": "Kitchen_Frame"}
    assert frame.state.moves == [("kfr:WanderWall/tkframe", "kfr:WanderWall/Kitchen_Frame")]
    assert _remotes(frame) == {"trip": "kfr:WanderWall/Kitchen_Frame/KFR_trip", "old": "kfr:KFR_old"}
    doc = reg.local_doc()
    assert doc["frame_folder"] == "Kitchen_Frame" and doc["renaming"] is None
    assert {a["folder"]: a["status"] for a in doc["albums"]} == {
        "WanderWall/Kitchen_Frame/KFR_trip": "active", "KFR_old": "active"}
    record = _cloud_doc(frame, TK)
    assert _record_key(frame, TK) == "kfr:WanderWall/Kitchen_Frame/.frame.yaml"
    assert record["frame_name"] == "Kitchen Frame"
    assert sorted(a["folder"] for a in record["albums"]) == ["KFR_old", "WanderWall/Kitchen_Frame/KFR_trip"]
    assert sync_service._is_syncing is False


def test_target_taken_keeps_the_folder(frame):
    frame.subdirs["kfr:WanderWall"] = ["kitchen"]
    frame.state.name = "Kitchen"
    result = asyncio.run(ffs.rename_to_frame_name())
    assert result["moved"] is False and "already exists" in result["reason"]
    assert frame.state.moves == [] and _remotes(frame)["trip"] == "kfr:WanderWall/tkframe/KFR_trip"
    assert _cloud_doc(frame, TK)["frame_name"] == "Kitchen"  # the name still updates in the record


def test_case_only_change_doesnt_move(frame):
    frame.state.name = "TKFrame"
    assert asyncio.run(ffs.rename_to_frame_name()) == {"moved": False, "folder": "tkframe"}
    assert frame.state.moves == []


def test_failed_move_changes_nothing(frame):
    frame.state.move_ok = False
    frame.state.name = "Kitchen"
    result = asyncio.run(ffs.rename_to_frame_name())
    assert result["moved"] is False and "Couldn't move" in result["reason"]
    assert _remotes(frame)["trip"] == "kfr:WanderWall/tkframe/KFR_trip"
    assert reg.local_doc()["renaming"] is None and reg.local_doc()["frame_folder"] == "tkframe"


def test_repoint_failure_moves_the_folder_back(frame, monkeypatch):
    def broken(old_prefix, new_prefix):
        raise OSError("disk full")
    monkeypatch.setattr(frame.manager, "repoint_remotes", broken)
    frame.state.name = "Kitchen"
    result = asyncio.run(ffs.rename_to_frame_name())
    assert result["moved"] is False and "disk full" in result["reason"]
    assert frame.state.moves == [("kfr:WanderWall/tkframe", "kfr:WanderWall/Kitchen"),
                                 ("kfr:WanderWall/Kitchen", "kfr:WanderWall/tkframe")]
    assert _record_key(frame, TK) == "kfr:WanderWall/tkframe/.frame.yaml"
    assert reg.local_doc()["renaming"] is None


def test_no_folder_yet_creates_it_under_the_new_name(cloud, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ffs, "get_settings", lambda: SimpleNamespace(frame=SimpleNamespace(name="Den")))
    monkeypatch.setattr(reg, "get_settings", lambda: SimpleNamespace(frame=SimpleNamespace(name="Den")))
    cloud.manager._save_sources([])
    result = asyncio.run(ffs.rename_to_frame_name())
    assert result == {"moved": False, "folder": "Den"}
    assert _record_key(cloud, TK) == "kfr:WanderWall/Den/.frame.yaml"


@pytest.mark.parametrize("record_in,points_at", [("Kitchen", "Kitchen"), ("tkframe", "tkframe")])
def test_interrupted_rename_is_settled_at_start(frame, record_in, points_at):
    """Power cut mid-rename: albums follow wherever the frame's record is now."""
    if record_in == "Kitchen":  # the move happened, the repoint didn't
        for key in [k for k in frame.files if k.startswith("kfr:WanderWall/tkframe/")]:
            frame.files["kfr:WanderWall/Kitchen/" + key[len("kfr:WanderWall/tkframe/"):]] = frame.files.pop(key)
    else:  # the move never happened, but one album was already pointed at the new folder
        frame.manager.repoint_remotes("kfr:WanderWall/tkframe/", "kfr:WanderWall/Kitchen/")
    reg.set_renaming({"from": "tkframe", "to": "Kitchen"})
    assert reg.frame_folder_for_new_albums("kfr") is None  # no new album during a rename
    assert asyncio.run(ffs.finish_interrupted()) == points_at
    assert _remotes(frame)["trip"] == f"kfr:WanderWall/{points_at}/KFR_trip"
    assert reg.local_doc()["renaming"] is None and reg.local_doc()["frame_folder"] == points_at


def test_unreadable_cloud_keeps_the_journal(frame, monkeypatch):
    async def offline(remote):
        return None
    monkeypatch.setattr(reg, "cloud_frames", offline)
    reg.set_renaming({"from": "tkframe", "to": "Kitchen"})
    assert asyncio.run(ffs.finish_interrupted()) is None
    assert reg.local_doc()["renaming"] == {"from": "tkframe", "to": "Kitchen"}


def test_sync_is_held_off_during_the_move():
    async def run():
        async with sync_service.paused():
            with pytest.raises(RuntimeError, match="already in progress"):
                await sync_service.sync_source("x", None, "kfr:KFR_x")
        assert sync_service._is_syncing is False
        sync_service._is_syncing = True
        try:
            with pytest.raises(TimeoutError):
                async with sync_service.paused(wait_seconds=0):
                    pass
        finally:
            sync_service._is_syncing = False
    asyncio.run(run())


def test_app_rename_route_starts_the_folder_rename_only_on_change(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ffs, "schedule_rename", lambda: calls.append("rename"))
    from src.api.routes import settings as settings_routes
    names = {"frame.name": "tkframe"}
    monkeypatch.setattr(settings_routes.config_manager, "set", lambda key, value: names.__setitem__(key, value))
    monkeypatch.setattr(settings_routes, "reload_settings", lambda: None)
    monkeypatch.setattr(settings_routes, "get_settings",
                        lambda: SimpleNamespace(frame=SimpleNamespace(name=names["frame.name"])))
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(device_name="test", role="admin")
    try:
        client = TestClient(app)
        assert client.put("/api/v1/settings/frame-name", json={"name": "tkframe"}).status_code == 200
        assert calls == []
        r = client.put("/api/v1/settings/frame-name", json={"name": "Kitchen"})
        assert r.status_code == 200 and r.json()["success"] is True
        assert calls == ["rename"]
    finally:
        app.dependency_overrides.pop(require_admin, None)
