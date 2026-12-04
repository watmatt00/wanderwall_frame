"""
Unit tests: cloud_layout, the one module that builds and reads Koofr paths (PL-214).

1.1 is a pure refactor, so every helper is checked against the inline code it
replaced (copied below as `old_*`) over the same inputs, including the odd ones
seen on real frames (mnbframe's lowercase `kfr_mnbframe`, `LVRK`, trailing `/`).
"""

import re

import pytest

from src.services import frame_registry
from src.services.source_manager import free_cloud_folder
from src.utils import cloud_layout as cl

OLD_FOLDER_RE = re.compile(r"^KFR_[A-Za-z0-9_]+$")

SPECS = [
    None, "", "koofr", "koofr:", "koofr:/", "koofr:KFR_trip", "koofr:KFR_trip/", "koofr:/KFR_trip",
    "kfr_tkframe:KFR_tkframe", "kfr-mnbframe:kfr_mnbframe", "kfr-mnbframe:LVRK", "koofr:Documents",
    "koofr:WanderWall/kframe/KFR_christmas", "koofr:a:b", "/home/pi/Pictures/x", "~/Pictures/x",
    "koofr:KFR_bad-name", "koofr:KFR_x/sub",
]


def old_folder_of(rclone_remote):
    """frame_registry._folder_of before PL-214."""
    if not rclone_remote or ":" not in rclone_remote:
        return None
    folder = rclone_remote.split(":", 1)[1].strip("/")
    return folder if OLD_FOLDER_RE.match(folder) else None


def old_app_remote_path(rclone_remote):
    """api/routes/folders.py before PL-214."""
    remote_path = None
    if rclone_remote and ":" in rclone_remote:
        cloud_path = rclone_remote.split(":", 1)[1]
        remote_path = f"/{cloud_path}" if not cloud_path.startswith("/") else cloud_path
    return remote_path


def old_manifest_folder(rclone_remote):
    """backup_service manifest `cloud_folder` before PL-214."""
    return rclone_remote.split(":", 1)[1] if rclone_remote and ":" in rclone_remote else None


@pytest.mark.parametrize("spec", SPECS)
def test_kfr_folder_matches_old(spec):
    """kfr_folder is the 5.0.x rule (demo reset keeps it), unchanged for every input."""
    assert cl.kfr_folder(spec) == old_folder_of(spec)


ACCEPT_ANY = {
    "koofr:KFR_trip": "KFR_trip", "koofr:KFR_trip/": "KFR_trip", "koofr:/KFR_trip": "KFR_trip",
    "kfr-mnbframe:kfr_mnbframe": "kfr_mnbframe", "kfr-mnbframe:LVRK": "LVRK", "koofr:Documents": "Documents",
    "koofr:My Photos": "My Photos", "koofr:KFR_bad-name": "KFR_bad-name",
    "koofr:WanderWall/kframe/KFR_christmas": "WanderWall/kframe/KFR_christmas",
    "koofr:WanderWall/kframe/LVRK": "WanderWall/kframe/LVRK",
    # never an album
    "koofr:": None, "koofr:/": None, "koofr:WanderWall": None, "koofr:WanderWall/kframe": None,
    "koofr:KFR_x/sub": None, "koofr:Other/kframe/KFR_x": None, "koofr:.picframe": None,
    "koofr:WanderWall/kframe/.frame.yaml": None, "koofr:WanderWall/../KFR_x": None, "koofr:a:b": None,
    "/home/pi/Pictures/x": None, "~/Pictures/x": None, None: None, "": None,
}


@pytest.mark.parametrize("spec,expected", ACCEPT_ANY.items())
def test_album_folder_accepts_any_name(spec, expected):
    """PL-216: the frame's own album counts whatever its name; the registry stores its path."""
    assert cl.album_folder(spec) == expected
    assert frame_registry._folder_of(spec) == expected


@pytest.mark.parametrize("name,ok", [
    ("KFR_x", True), ("LVRK", True), ("My Photos", True), ("x" * 100, True),
    ("", False), (".hidden", False), ("..", False), ("a/b", False), ("a\\b", False), ("a:b", False),
    (" lead", False), ("trail ", False), ("tab\there", False), ("x" * 101, False), (None, False), (5, False),
])
def test_valid_folder_name(name, ok):
    assert cl.valid_folder_name(name) is ok


def test_album_display_name():
    assert cl.album_display_name("KFR_big_trip") == "big trip"
    assert cl.album_display_name("kfr_mnbframe") == "mnbframe"
    assert cl.album_display_name("WanderWall/kframe/KFR_home") == "home"
    assert cl.album_display_name("LVRK") == "LVRK"
    assert cl.album_display_name("KFR_") == "KFR_"


def test_frame_paths():
    assert cl.frames_root("koofr") == "koofr:WanderWall"
    assert cl.frame_dir("koofr", "kframe") == "koofr:WanderWall/kframe"
    assert cl.frame_record("koofr", "kframe") == "koofr:WanderWall/kframe/.frame.yaml"


def test_free_frame_folder():
    taken = {"kframe", "Mo_s_Frame"}
    assert cl.free_frame_folder("kframe", taken) == "kframe_2"
    assert cl.free_frame_folder("Mo's frame", taken) == "Mo_s_frame_2"
    assert cl.free_frame_folder("bfframe", taken) == "bfframe"
    assert {"kframe_2", "Mo_s_frame_2", "bfframe"} <= taken


@pytest.mark.parametrize("spec", SPECS)
def test_app_remote_path_matches_old(spec):
    """/api/folders remote_path (the app's upload destination) is unchanged."""
    assert cl.app_remote_path(spec) == old_app_remote_path(spec)


@pytest.mark.parametrize("spec", SPECS)
def test_raw_path_matches_old_manifest(spec):
    """Backup manifests store the same cloud_folder."""
    assert cl.raw_path(spec) == old_manifest_folder(spec)


@pytest.mark.parametrize("spec", ["koofr:KFR_x", "kfr_tkframe:", "a:b:c", "noremote"])
def test_remote_name_matches_old(spec):
    """get_sync_status checks the same account root."""
    assert cl.account_root(cl.remote_name(spec)) == spec.split(":")[0] + ":"


def test_builders_give_todays_paths():
    """Album, account and registry paths come out as in 5.0.x."""
    assert cl.album_remote("koofr", "KFR_trip") == "koofr:KFR_trip"
    assert cl.account_root("kfr_tkframe") == "kfr_tkframe:"
    assert cl.registry_dir("koofr") == "koofr:.picframe/frames"
    assert cl.registry_file("koofr", "10000000abcd") == "koofr:.picframe/frames/10000000abcd.yaml"
    assert frame_registry._cloud_path("koofr", "10000000abcd") == "koofr:.picframe/frames/10000000abcd.yaml"
    assert frame_registry.CLOUD_DIR == ".picframe/frames"
    assert frame_registry.FOLDER_RE.pattern == OLD_FOLDER_RE.pattern


def test_parse_old_layout():
    """A top-level album: folder is the path, no frame."""
    cp = cl.parse_remote("koofr:/KFR_trip/")
    assert (cp.remote, cp.path, cp.folder, cp.frame, cp.top_level) == ("koofr", "KFR_trip", "KFR_trip", None, True)


def test_parse_new_layout():
    """WanderWall/<frame>/<album>: frame and album folder both read."""
    cp = cl.parse_remote("koofr:WanderWall/kframe/KFR_christmas")
    assert (cp.folder, cp.frame, cp.top_level) == ("KFR_christmas", "kframe", False)


def test_parse_keeps_names_as_written():
    """mnbframe's folders keep their case and names; no KFR_ rule in the parser."""
    assert cl.parse_remote("kfr-mnbframe:kfr_mnbframe").folder == "kfr_mnbframe"
    assert cl.parse_remote("kfr-mnbframe:LVRK").folder == "LVRK"


@pytest.mark.parametrize("spec", [None, "", "koofr", "/home/pi/Pictures/x", "~/Pictures/x", "bad name:KFR_x"])
def test_parse_rejects_non_remotes(spec):
    """Local paths, a missing colon or a bad remote name are not remotes."""
    assert cl.parse_remote(spec) is None


def test_parse_whole_account_and_other_paths():
    """The whole account has no folder; a WanderWall path of another depth has no frame."""
    root = cl.parse_remote("koofr:")
    assert (root.folder, root.frame, root.top_level) == (None, None, False)
    assert cl.parse_remote("koofr:WanderWall/kframe").frame is None
    assert cl.parse_remote("koofr:Other/kframe/KFR_x").frame is None


def test_new_album_folder_is_source_managers():
    """source_manager.free_cloud_folder is the module's function (same name for its callers)."""
    assert free_cloud_folder is cl.new_album_folder
    taken = {"KFR_Trip", "Documents"}
    assert cl.new_album_folder("trip", taken) == "KFR_trip_2"
    assert "KFR_trip_2" in taken
    assert cl.new_album_folder("a b/c", set()) == "KFR_a_b_c"
    assert cl.new_album_folder("", set()) == "KFR_album"


@pytest.mark.parametrize("name,expected", [
    ("kframe", "kframe"),
    ("Mo's Frame!", "Mo_s_Frame"),
    ("  bf-frame ", "bf-frame"),
    (".hidden", "hidden"),
    ("../etc", "etc"),
    ("", "frame"),
    ("!!!", "frame"),
    ("x" * 80, "x" * 60),
])
def test_frame_folder_name(name, expected):
    """Frame names become safe folder names: no slash, no leading dot, length capped."""
    assert cl.frame_folder_name(name) == expected
