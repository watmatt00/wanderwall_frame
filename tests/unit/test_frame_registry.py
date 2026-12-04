"""
Unit tests: the frame album registry (PL-147 follow-up) — each frame's list of
the albums it owns, kept locally and in the cloud (WanderWall/<frame>/.frame.yaml since
PL-216; frames on 5.0.x wrote .picframe/frames/<serial>.yaml, still read), through
deletes, reinstalls, SD card moves and takeovers. The cloud is faked.
"""

import asyncio
import fnmatch
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from src.api.app import app
from src.services import frame_registry as reg
from src.services import source_manager as sm
from src.services.source_manager import PhotoSource, SourceManager
from src.utils.rclone import RcloneResult

LAN = ("192.168.1.50", 50000)
TK = "1000000002343a2b"     # tkframe's board
NEW = "10000000abcd1234"    # a replacement board
KF = "10000000aaaa0001"     # kframe


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    """A fake Koofr account (remote "kfr"), a temp registry and albums, on board TK."""
    state = SimpleNamespace(files={}, dirs=["Documents"], subdirs={}, board=TK, upload_ok=True,
                            user="me@example.com", list_ok=True)

    async def list_files(remote):
        prefix = remote.rstrip("/") + "/"
        return [p[len(prefix):] for p in state.files if p.startswith(prefix)]

    async def cat(remote_file, max_bytes=1024 * 1024):
        return state.files.get(remote_file)

    async def copyto(local_file, remote_dest):
        if not state.upload_ok:
            return RcloneResult(success=False, error="network down")
        state.files[remote_dest] = local_file.read_bytes()
        return RcloneResult(success=True)

    async def list_dirs(remote):
        """Top level: state.dirs. Deeper: state.subdirs plus folders holding files ([] if none)."""
        if not state.list_ok:
            return None
        if remote == "kfr:":
            return list(state.dirs)
        prefix = remote.rstrip("/") + "/"
        found = list(state.subdirs.get(remote, []))
        for p in state.files:
            rest = p[len(prefix):] if p.startswith(prefix) else ""
            if "/" in rest and rest.split("/", 1)[0] not in found:
                found.append(rest.split("/", 1)[0])
        return found

    async def find_files(remote, include, max_depth):
        prefix = remote.rstrip("/") + "/"
        rel = [p[len(prefix):] for p in state.files if p.startswith(prefix)]
        return [r for r in rel if r.count("/") < max_depth and fnmatch.fnmatch(r, include.lstrip("/"))]

    async def koofr():
        return "kfr"

    async def koofr_user(remote):
        return state.user

    monkeypatch.setattr(reg, "rclone_list_files", list_files)
    monkeypatch.setattr(reg, "rclone_cat", cat)
    monkeypatch.setattr(reg, "rclone_copyto", copyto)
    monkeypatch.setattr(reg, "rclone_list_dirs", list_dirs)
    monkeypatch.setattr(reg, "rclone_find_files", find_files)
    monkeypatch.setattr(reg, "_koofr_remote", koofr)
    monkeypatch.setattr(reg, "_koofr_user", koofr_user)
    monkeypatch.setattr(reg, "board_serial", lambda: state.board)
    monkeypatch.setattr(reg, "get_settings", lambda: SimpleNamespace(frame=SimpleNamespace(name="tkframe")))
    monkeypatch.setattr(reg, "LOCAL_PATH", tmp_path / "frame_albums.yaml")
    monkeypatch.setattr(reg, "LEGACY_DELETED_PATH", tmp_path / "deleted_albums.yaml")
    monkeypatch.setattr(reg, "_loop", None)
    monkeypatch.setattr(reg, "_schedule", lambda coro: coro.close())  # push explicitly in tests

    manager = SourceManager(tmp_path / "sources.yaml")
    manager.add_listener(reg.note_change)
    monkeypatch.setattr(sm, "source_manager", manager)
    state.manager = manager
    state.tmp = tmp_path
    return state


def _add(cloud, sid, name=None):
    cloud.manager._save_sources(cloud.manager.list_sources() + [
        PhotoSource(id=sid, name=name or sid.title(), local_path=str(cloud.tmp / sid), rclone_remote=f"kfr:KFR_{sid}"),
    ])
    if f"KFR_{sid}" not in cloud.dirs:
        cloud.dirs.append(f"KFR_{sid}")


def _remove(cloud, sid):
    cloud.manager._save_sources([s for s in cloud.manager.list_sources() if s.id != sid])


def _record_key(cloud, serial):
    """The cloud key of a frame's .frame.yaml (found by serial, as the frame does), or KeyError."""
    for key, data in cloud.files.items():
        if fnmatch.fnmatch(key, "kfr:WanderWall/*/.frame.yaml") and yaml.safe_load(data).get("serial") == serial:
            return key
    raise KeyError(serial)


def _cloud_doc(cloud, serial):
    """A frame's record in WanderWall/, else its 5.0.x file."""
    try:
        return yaml.safe_load(cloud.files[_record_key(cloud, serial)])
    except KeyError:
        return yaml.safe_load(cloud.files[f"kfr:.picframe/frames/{serial}.yaml"])


def _put_frame(cloud, serial, name, albums, last_seen="2020-01-01T00:00:00+00:00", **extra):
    doc = {"serial": serial, "frame_name": name, "last_seen": last_seen, "albums": albums, **extra}
    cloud.files[f"kfr:.picframe/frames/{serial}.yaml"] = yaml.safe_dump(doc).encode()
    for a in albums:
        if a["folder"] not in cloud.dirs:
            cloud.dirs.append(a["folder"])


def _statuses(doc):
    return {a["folder"]: a["status"] for a in doc["albums"]}


def _start():
    async def run():
        reg.start()
    asyncio.run(run())


# --- Local list ----------------------------------------------------------------

def test_albums_are_marked_deleted_never_removed(cloud):
    _add(cloud, "trip")
    _add(cloud, "kids")
    _remove(cloud, "trip")
    assert _statuses(reg.local_doc()) == {"KFR_trip": "deleted", "KFR_kids": "active"}
    assert reg.local_doc()["albums"][0]["deleted_at"]
    _add(cloud, "trip")
    assert _statuses(reg.local_doc()) == {"KFR_trip": "active", "KFR_kids": "active"}
    assert (reg.LOCAL_PATH.stat().st_mode & 0o777) == 0o600


def test_legacy_deletions_are_folded_in(cloud):
    reg.LEGACY_DELETED_PATH.write_text(yaml.safe_dump({"albums": [
        {"id": "old", "name": "Old", "rclone_remote": "koofr:KFR_old", "deleted_at": "2026-10-18T10:00:00+00:00"},
        {"id": "linked", "name": "Linked", "rclone_remote": "koofr:Documents"},  # any name counts (PL-216)
        {"id": "bad", "name": "Bad", "rclone_remote": "koofr:.hidden"},
    ]}))
    doc = reg.local_doc()
    assert doc["serial"] == TK
    assert doc["albums"] == [{"folder": "KFR_old", "name": "Old", "status": "deleted",
                              "deleted_at": "2026-10-18T10:00:00+00:00"},
                             {"folder": "Documents", "name": "Linked", "status": "deleted"}]


def test_board_serial_from_cpuinfo(tmp_path, monkeypatch):
    cpuinfo = tmp_path / "cpuinfo"
    cpuinfo.write_text("processor\t: 0\nSerial\t\t: 1000000002343A2B\nModel\t: Raspberry Pi\n")
    monkeypatch.setattr(reg, "SERIAL_SOURCES", (tmp_path / "missing", cpuinfo))
    assert reg.board_serial() == TK


# --- Cloud copy and account --------------------------------------------------------

def test_first_push_on_shared_account(cloud):
    cloud.dirs.append("KFR_kframe")  # another frame's folder, from before the registry
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    doc = _cloud_doc(cloud, TK)
    assert doc["account"] == "shared" and doc["frame_name"] == "tkframe" and doc["last_seen"]
    assert doc["albums"] == [{"folder": "KFR_trip", "name": "Trip", "status": "active"}]
    assert "pending_swap" not in doc and "last_pushed" not in doc  # local-only fields stay local
    assert reg.local_doc()["last_pushed"]


def test_first_push_on_fresh_account_is_dedicated(cloud):
    _add(cloud, "trip")
    asyncio.run(reg.push())
    assert _cloud_doc(cloud, TK)["account"] == "dedicated"
    # Stays dedicated once decided, even with folders appearing later
    cloud.dirs.append("KFR_stray")
    asyncio.run(reg.push())
    assert _cloud_doc(cloud, TK)["account"] == "dedicated"


def test_dedicated_counts_as_shared_once_another_frame_appears(cloud):
    _add(cloud, "trip")
    asyncio.run(reg.push())
    cloud.dirs.append("KFR_stray")
    assert asyncio.run(reg.cloud_view())["dedicated"] is True
    _put_frame(cloud, KF, "kframe", [{"folder": "KFR_kframe", "name": "Home", "status": "active"}])
    view = asyncio.run(reg.cloud_view())
    assert view["dedicated"] is False
    assert [u["folder"] for u in view["unclaimed"]] == ["KFR_stray"]  # KFR_kframe is claimed


def test_reinstall_gets_albums_back_from_cloud(cloud):
    _put_frame(cloud, TK, "tkframe", [
        {"folder": "KFR_tkf1", "name": "tkf1", "status": "active"},
        {"folder": "KFR_heic", "name": "Heic1", "status": "deleted", "deleted_at": "2026-10-01T00:00:00+00:00"},
    ], account="shared")
    # Fresh SD card: no local list, no albums
    assert asyncio.run(reg.push()) is True
    view = asyncio.run(reg.cloud_view())
    assert [(m["folder"], m["name"]) for m in view["mine"]] == [("KFR_heic", "Heic1"), ("KFR_tkf1", "tkf1")]
    assert _statuses(_cloud_doc(cloud, TK)) == {"KFR_tkf1": "deleted", "KFR_heic": "deleted"}
    assert reg.local_doc()["account"] == "shared"


def test_upload_failure_is_retried_later(cloud):
    cloud.upload_ok = False
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is False
    assert reg.local_doc()["last_pushed"] is None
    cloud.upload_ok = True
    assert asyncio.run(reg.push()) is True


# --- SD card moved to another Pi -------------------------------------------------------

def _tkframe_with_history(cloud):
    _add(cloud, "tkf1")
    _add(cloud, "heic", "Heic1")
    _remove(cloud, "heic")
    asyncio.run(reg.push())
    cloud.board = NEW


def test_card_moved_asks_then_keeps_albums(cloud):
    _tkframe_with_history(cloud)
    _start()
    assert reg.banner()["pending_swap"] == "…343a2b"
    assert asyncio.run(reg.push()) is False  # nothing written until answered

    result = asyncio.run(reg.resolve_swap(moved=True))
    assert result["cloud_updated"] is True
    assert reg.banner()["pending_swap"] is None
    assert _statuses(_cloud_doc(cloud, NEW)) == {"KFR_tkf1": "active", "KFR_heic": "deleted"}
    # Same frame on a new board: it keeps the folder, and its record replaces the old board's (PL-217)
    assert _record_key(cloud, NEW) == "kfr:WanderWall/tkframe/.frame.yaml"
    assert [k for k in cloud.files if k.endswith(".frame.yaml")] == ["kfr:WanderWall/tkframe/.frame.yaml"]
    assert reg.local_doc()["pending_replace"] == [] and reg.local_doc()["adopt_from"] is None
    # The old board's file no longer counts as another frame
    view = asyncio.run(reg.cloud_view())
    assert view["frames"] == [] and [m["folder"] for m in view["mine"]] == ["KFR_heic"]


def test_card_copied_gets_its_own_folder(cloud):
    """Copied: a second frame; the original keeps WanderWall/tkframe, the copy gets tkframe_2."""
    _tkframe_with_history(cloud)
    _start()
    asyncio.run(reg.resolve_swap(moved=False))
    assert _record_key(cloud, NEW) == "kfr:WanderWall/tkframe_2/.frame.yaml"
    assert _record_key(cloud, TK) == "kfr:WanderWall/tkframe/.frame.yaml"


def test_card_copied_starts_a_new_frame(cloud):
    _tkframe_with_history(cloud)
    _start()
    asyncio.run(reg.resolve_swap(moved=False))
    assert _statuses(_cloud_doc(cloud, NEW)) == {"KFR_tkf1": "active"}  # the original keeps Heic1
    assert _cloud_doc(cloud, NEW)["account"] == "shared"
    assert _cloud_doc(cloud, TK).get("replaced_by") is None
    view = asyncio.run(reg.cloud_view())
    assert view["mine"] == [] and view["unclaimed"] == []  # KFR_heic is the original's
    assert [f["frame_name"] for f in view["frames"]] == ["tkframe"]


def test_card_back_on_its_board_clears_the_question(cloud):
    _tkframe_with_history(cloud)
    _start()
    cloud.board = TK
    _start()
    assert reg.banner()["pending_swap"] is None


def test_swap_answer_without_a_move_is_refused(cloud):
    with pytest.raises(reg.RegistryError):
        asyncio.run(reg.resolve_swap(moved=True))


# --- Takeover (new board, fresh SD card) ---------------------------------------------------

def test_takeover_of_recent_frame_needs_its_name(cloud):
    now = reg._now()
    _put_frame(cloud, KF, "kframe", [{"folder": "KFR_home", "name": "Home", "status": "deleted"}], last_seen=now)
    with pytest.raises(reg.RegistryError, match="Type its name"):
        asyncio.run(reg.take_over(KF, ""))
    assert _cloud_doc(cloud, KF).get("replaced_by") is None
    result = asyncio.run(reg.take_over(KF, " KFrame "))
    assert result == {"frame_name": "kframe", "albums_added": 1, "cloud_updated": True}
    assert _cloud_doc(cloud, KF)["replaced_by"] == TK
    assert [m["folder"] for m in asyncio.run(reg.cloud_view())["mine"]] == ["KFR_home"]


def test_takeover_of_old_frame_needs_no_name(cloud):
    _put_frame(cloud, KF, "kframe", [{"folder": "KFR_home", "name": "Home", "status": "active"}])
    assert asyncio.run(reg.take_over(KF))["albums_added"] == 1
    with pytest.raises(reg.RegistryError, match="already taken over"):
        asyncio.run(reg.take_over(KF))


@pytest.mark.parametrize("serial", [TK, "../etc", "ffff0000ffff0000"])
def test_takeover_refuses_self_invalid_or_unknown(cloud, serial):
    with pytest.raises(reg.RegistryError):
        asyncio.run(reg.take_over(serial, "x"))


def test_taken_over_frame_sees_banner_and_can_undo(cloud):
    _add(cloud, "trip")
    asyncio.run(reg.push())
    doc = _cloud_doc(cloud, TK)
    doc.update(replaced_by=NEW, replaced_at="2026-10-19T12:00:00+00:00")
    cloud.files[_record_key(cloud, TK)] = yaml.safe_dump(doc).encode()  # another frame took it over

    asyncio.run(reg.push())
    assert reg.banner() == {"pending_swap": None, "replaced_by": "…" + NEW[-6:],
                            "replaced_at": "2026-10-19T12:00:00+00:00"}
    assert asyncio.run(reg.undo_takeover()) == {"undone": "…" + NEW[-6:]}
    assert _cloud_doc(cloud, TK)["replaced_by"] is None
    asyncio.run(reg.push())  # not re-adopted from the cloud
    assert reg.banner()["replaced_by"] is None


# --- Dashboard routes ------------------------------------------------------------------

def test_routes(cloud):
    client = TestClient(app, client=LAN)
    assert client.post("/api/albums/frame-swap", json={"moved": True}).json()["ok"] is False
    _put_frame(cloud, KF, "kframe", [{"folder": "KFR_home", "name": "Home", "status": "deleted"}])
    r = client.post("/api/albums/take-over", json={"serial": KF})
    assert r.json()["ok"] is True
    assert client.post("/api/albums/undo-takeover").json() == {"ok": False, "error": "This frame hasn't been taken over."}
    assert client.get("/dashboard/status").json()["registry"]["pending_swap"] is None


@pytest.mark.parametrize("path", ["/api/albums/frame-swap", "/api/albums/take-over", "/api/albums/undo-takeover"])
def test_routes_are_lan_only(cloud, path):
    r = TestClient(app, client=("8.8.8.8", 50000)).post(path, json={"moved": True, "serial": KF})
    assert r.status_code == 403


# --- Koofr account change ------------------------------------------------------------

def _new_account(cloud, user="apple@example.com"):
    """Point the frame at an empty Koofr account."""
    cloud.files.clear()
    cloud.dirs[:] = ["My documents"]
    cloud.user = user


def test_new_account_starts_a_fresh_list(cloud):
    _add(cloud, "trip")
    _add(cloud, "kids")
    _remove(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    assert reg.local_doc()["koofr_user"] == "me@example.com"

    _new_account(cloud)
    _add(cloud, "demo")  # the push from this change is dropped in tests; push below
    assert asyncio.run(reg.push()) is True
    doc = reg.local_doc()
    assert _statuses(doc) == {"KFR_kids": "active", "KFR_demo": "active"}
    assert doc["koofr_user"] == "apple@example.com"
    assert doc["account"] == "dedicated"  # decided again: every KFR_* on the new account is this frame's
    cloud_doc = _cloud_doc(cloud, TK)
    assert cloud_doc["koofr_user"] == "apple@example.com"
    assert "KFR_trip" not in _statuses(cloud_doc)


def test_old_list_copied_to_the_new_account_is_replaced(cloud):
    """tkframe 2026-10-26: switched account before koofr_user existed; its old list was pushed to the new account."""
    reg.LOCAL_PATH.write_text(yaml.safe_dump({
        "serial": TK, "frame_name": "tkframe", "account": "shared",
        "albums": [{"folder": "KFR_tkf1", "name": "tkf1", "status": "deleted"},
                   {"folder": "KFR_heic", "name": "Heic1", "status": "deleted"}],
    }))
    _new_account(cloud)
    _put_frame(cloud, TK, "tkframe", [{"folder": "KFR_tkf1", "name": "tkf1", "status": "deleted"}],
               account="shared")
    cloud.dirs.remove("KFR_tkf1")  # _put_frame adds the folder; it's on the old account only
    _add(cloud, "tester")
    assert asyncio.run(reg.push()) is True
    doc = reg.local_doc()
    assert _statuses(doc) == {"KFR_tester": "active"}
    assert doc["account"] == "dedicated"
    assert doc["koofr_user"] == "apple@example.com"
    assert _statuses(_cloud_doc(cloud, TK)) == {"KFR_tester": "active"}


def test_old_list_on_the_same_account_is_kept(cloud):
    """A frame from before koofr_user (kframe): deleted albums' folders are still there, so keep the list."""
    reg.LOCAL_PATH.write_text(yaml.safe_dump({
        "serial": TK, "frame_name": "tkframe", "account": "shared",
        "albums": [{"folder": "KFR_old", "name": "Old", "status": "deleted"}],
    }))
    cloud.dirs.append("KFR_old")
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    doc = reg.local_doc()
    assert _statuses(doc) == {"KFR_old": "deleted", "KFR_trip": "active"}
    assert doc["account"] == "shared"
    assert doc["koofr_user"] == "me@example.com"


def test_unreadable_login_changes_nothing_and_login_is_normalised(cloud):
    _add(cloud, "trip")
    _remove(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    cloud.user = None  # login unreadable: no change
    assert asyncio.run(reg.push()) is True
    doc = reg.local_doc()
    assert doc["koofr_user"] == "me@example.com"
    assert _statuses(doc) == {"KFR_trip": "deleted"}
    assert reg._parse_doc("koofr_user: ' Me@Example.com '")["koofr_user"] == "me@example.com"


def test_unlistable_cloud_skips_the_push(cloud, monkeypatch):
    reg.LOCAL_PATH.write_text(yaml.safe_dump({
        "serial": TK, "albums": [{"folder": "KFR_old", "name": "Old", "status": "deleted"}],
    }))

    async def no_dirs(remote):
        return None

    monkeypatch.setattr(reg, "rclone_list_dirs", no_dirs)
    assert asyncio.run(reg.push()) is False
    assert _statuses(reg.local_doc()) == {"KFR_old": "deleted"}


# --- Frame record in WanderWall/<frame>/.frame.yaml (PL-216) ------------------------------

def _put_record(cloud, folder, serial, name, albums, last_seen="2020-01-01T00:00:00+00:00", **extra):
    """A frame record in WanderWall/<folder>/.frame.yaml (a frame on 5.1)."""
    doc = {"serial": serial, "frame_name": name, "last_seen": last_seen, "albums": albums, **extra}
    cloud.files[f"kfr:WanderWall/{folder}/.frame.yaml"] = yaml.safe_dump(doc).encode()


def test_first_push_writes_the_frame_record_only(cloud):
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    assert _record_key(cloud, TK) == "kfr:WanderWall/tkframe/.frame.yaml"
    assert f"kfr:.picframe/frames/{TK}.yaml" not in cloud.files
    assert reg.local_doc()["frame_folder"] == "tkframe"
    assert "frame_folder" not in _cloud_doc(cloud, TK)  # local-only


def test_old_record_is_copied_across_and_left_in_place(cloud):
    """Reinstall on 5.1: albums come back from the 5.0.x file; the file itself isn't touched."""
    _put_frame(cloud, TK, "tkframe", [{"folder": "KFR_old", "name": "Old", "status": "deleted"}])
    old = cloud.files[f"kfr:.picframe/frames/{TK}.yaml"]
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    assert _statuses(_cloud_doc(cloud, TK)) == {"KFR_old": "deleted", "KFR_trip": "active"}
    assert _record_key(cloud, TK) == "kfr:WanderWall/tkframe/.frame.yaml"
    assert cloud.files[f"kfr:.picframe/frames/{TK}.yaml"] == old


def test_own_folder_is_found_by_serial(cloud):
    """Renamed frame (or folder renamed by hand): it keeps writing to the folder its record is in."""
    _put_record(cloud, "old_name", TK, "old name", [{"folder": "KFR_old", "name": "Old", "status": "deleted"}])
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    assert _record_key(cloud, TK) == "kfr:WanderWall/old_name/.frame.yaml"
    assert "kfr:WanderWall/tkframe/.frame.yaml" not in cloud.files
    assert _statuses(_cloud_doc(cloud, TK)) == {"KFR_old": "deleted", "KFR_trip": "active"}


def test_taken_folder_name_gets_a_suffix(cloud):
    """Another frame (or a stray folder) already has WanderWall/tkframe: this one goes to tkframe_2."""
    _put_record(cloud, "TKframe", KF, "tkframe", [])
    cloud.subdirs["kfr:WanderWall"] = ["tkframe_2_not"]
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    assert _record_key(cloud, TK) == "kfr:WanderWall/tkframe_2/.frame.yaml"
    assert yaml.safe_load(cloud.files["kfr:WanderWall/TKframe/.frame.yaml"])["serial"] == KF


def test_frames_are_read_from_both_places_new_wins(cloud):
    _put_frame(cloud, KF, "kframe old", [{"folder": "KFR_a", "name": "A", "status": "active"}])
    _put_record(cloud, "kframe", KF, "kframe", [{"folder": "KFR_b", "name": "B", "status": "active"}])
    _put_frame(cloud, NEW, "bfframe", [])
    frames = asyncio.run(reg.cloud_frames("kfr"))
    assert frames[KF]["frame_name"] == "kframe" and frames[KF]["frame_folder"] == "kframe"
    assert frames[NEW]["frame_folder"] is None


def test_two_folders_with_one_serial_newest_wins(cloud):
    _put_record(cloud, "a", KF, "kframe", [], last_seen="2026-12-01T00:00:00+00:00")
    _put_record(cloud, "b", KF, "kframe", [], last_seen="2026-12-03T00:00:00+00:00")
    _put_record(cloud, "c", KF, "kframe", [], last_seen="2026-11-01T00:00:00+00:00")
    assert asyncio.run(reg.cloud_frames("kfr"))[KF]["frame_folder"] == "b"


def test_bad_records_are_skipped(cloud):
    """A folder named oddly, a record without a serial, a record deeper down: ignored."""
    cloud.files["kfr:WanderWall/x/.frame.yaml"] = b"not: [valid"
    cloud.files["kfr:WanderWall/y/.frame.yaml"] = yaml.safe_dump({"frame_name": "no serial"}).encode()
    cloud.files["kfr:WanderWall/z/KFR_a/.frame.yaml"] = yaml.safe_dump({"serial": KF}).encode()
    assert asyncio.run(reg.cloud_frames("kfr")) == {}


def test_takeover_marks_the_other_frames_record(cloud):
    _put_record(cloud, "kframe", KF, "kframe", [{"folder": "KFR_home", "name": "Home", "status": "active"}])
    cloud.dirs.append("KFR_home")
    _add(cloud, "trip")
    assert asyncio.run(reg.take_over(KF))["albums_added"] == 1
    assert yaml.safe_load(cloud.files["kfr:WanderWall/kframe/.frame.yaml"])["replaced_by"] == TK
    assert _record_key(cloud, TK) == "kfr:WanderWall/tkframe/.frame.yaml"


def test_unlistable_frames_root_skips_the_push(cloud, monkeypatch):
    async def fail(remote, include, max_depth):
        return None
    monkeypatch.setattr(reg, "rclone_find_files", fail)
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is False
    assert not cloud.files


def test_any_album_folder_name_is_the_frames(cloud):
    """mnbframe: kfr_mnbframe and LVRK fail ^KFR_, so its record listed no albums before PL-216."""
    cloud.manager._save_sources([
        PhotoSource(id="kfr_mnbframe", name="mnbframe", local_path=str(cloud.tmp / "a"), rclone_remote="kfr:kfr_mnbframe"),
        PhotoSource(id="LVRK", name="Lawson", local_path=str(cloud.tmp / "b"), rclone_remote="kfr:LVRK"),
        PhotoSource(id="local", name="Local", local_path=str(cloud.tmp / "c"), rclone_remote=None),
    ])
    assert asyncio.run(reg.push()) is True
    assert _cloud_doc(cloud, TK)["albums"] == [
        {"folder": "kfr_mnbframe", "name": "mnbframe", "status": "active"},
        {"folder": "LVRK", "name": "Lawson", "status": "active"},
    ]


def test_cloud_view_any_name_and_own_folder(cloud):
    """Deleted LVRK comes back as this frame's; so does anything in its own folder.
    Unlisted non-KFR folders at the top and other frames' folders are never offered."""
    cloud.manager._save_sources([
        PhotoSource(id="LVRK", name="Lawson", local_path=str(cloud.tmp / "b"), rclone_remote="kfr:LVRK"),
    ])
    cloud.dirs += ["LVRK", "Personal", "KFR_loose", "WanderWall"]
    _remove(cloud, "LVRK")
    assert asyncio.run(reg.push()) is True
    cloud.subdirs["kfr:WanderWall/tkframe"] = ["KFR_inside"]
    _put_record(cloud, "kframe", KF, "kframe", [{"folder": "WanderWall/kframe/KFR_home", "name": "Home",
                                                 "status": "active"}])
    cloud.subdirs["kfr:WanderWall/kframe"] = ["KFR_home", "KFR_unlisted"]
    view = asyncio.run(reg.cloud_view())
    assert [(e["folder"], e["name"]) for e in view["mine"]] == [
        ("LVRK", "Lawson"), ("WanderWall/tkframe/KFR_inside", "inside")]
    assert view["unclaimed"] == [{"folder": "KFR_loose"}]
    assert [f["frame_name"] for f in view["frames"]] == ["kframe"]


def test_cloud_view_after_takeover_offers_the_frames_nested_albums(cloud):
    _put_record(cloud, "kframe", KF, "kframe", [{"folder": "WanderWall/kframe/KFR_home", "name": "Home",
                                                 "status": "active"}])
    cloud.subdirs["kfr:WanderWall/kframe"] = ["KFR_home", "KFR_unlisted"]
    asyncio.run(reg.take_over(KF))
    view = asyncio.run(reg.cloud_view())
    assert [(e["folder"], e["name"]) for e in view["mine"]] == [("WanderWall/kframe/KFR_home", "Home")]


def test_new_account_keeps_the_frames_folder(cloud):
    """A record from the old list on the new account isn't merged, but its folder is reused (no second folder)."""
    reg.LOCAL_PATH.write_text(yaml.safe_dump({
        "serial": TK, "frame_name": "tkframe", "koofr_user": "me@example.com",
        "albums": [{"folder": "KFR_tkf1", "name": "tkf1", "status": "deleted"}],
    }))
    _new_account(cloud)
    _put_record(cloud, "tk_old", TK, "tkframe", [{"folder": "KFR_tkf1", "name": "tkf1", "status": "deleted"}],
                koofr_user="me@example.com")
    _add(cloud, "tester")
    assert asyncio.run(reg.push()) is True
    assert _record_key(cloud, TK) == "kfr:WanderWall/tk_old/.frame.yaml"
    assert [k for k in cloud.files if k.endswith(".frame.yaml")] == ["kfr:WanderWall/tk_old/.frame.yaml"]
    assert _statuses(_cloud_doc(cloud, TK)) == {"KFR_tester": "active"}


# --- Folder for new albums (PL-215) --------------------------------------------------------

def test_frame_folder_for_new_albums_only_for_this_login(cloud, monkeypatch):
    monkeypatch.setattr(reg, "_koofr_user_sync", lambda remote: cloud.user)
    assert reg.frame_folder_for_new_albums("kfr") is None  # never pushed: not known yet
    _add(cloud, "trip")
    assert asyncio.run(reg.push()) is True
    assert reg.frame_folder_for_new_albums("kfr") == "tkframe"
    cloud.user = "other@example.com"  # Save & Verify with a new login, before the next push
    assert reg.frame_folder_for_new_albums("kfr") is None
    cloud.user = "me@example.com"
    with reg._lock():
        doc = reg._load_or_init()
        doc["pending_swap"] = NEW
        reg._write_local(doc)
    assert reg.frame_folder_for_new_albums("kfr") is None


def test_note_moved_keeps_one_entry(cloud):
    _add(cloud, "trip")
    _remove(cloud, "trip")
    reg.note_moved("KFR_trip", "WanderWall/tkframe/KFR_trip")
    assert _statuses(reg.local_doc()) == {"WanderWall/tkframe/KFR_trip": "deleted"}
    reg.note_moved("WanderWall/tkframe/KFR_trip", "../etc")  # invalid: ignored
    assert _statuses(reg.local_doc()) == {"WanderWall/tkframe/KFR_trip": "deleted"}
