"""
WanderWall - Where things live in the cloud (PL-214).

Every Koofr path the frame builds or reads goes through this module, so the
move to one `WanderWall/<frame>/` folder per frame (epic PL-212) changes one
place. An rclone remote spec is "<remote name>:<path inside the account>",
e.g. "kfr_tkframe:KFR_beach".

New albums go to `WanderWall/<frame folder>/KFR_<id>` (PL-215); albums made
before 5.1 sit at the top of the account as KFR_<id> until they're moved
(Recover moves one in; PL-218 moves the rest). Each frame's record is
`WanderWall/<frame folder>/.frame.yaml` (PL-216); frames on 5.0.x wrote
`.picframe/frames/<serial>.yaml`, which is still read.

An album is the frame's because of where it is or what points to it, never its
name (PL-216): any folder the frame's own sources point to (`album_folder`), at
the top of the account or as WanderWall/<frame>/<album>. Scanning the top of
the account for folders nobody uses still looks only at KFR_* (`FOLDER_RE`):
personal folders live there.
"""

import re
from dataclasses import dataclass
from typing import Optional

# Prefix of every album folder the frame creates; kept so another cloud could be added later
ALBUM_PREFIX = "KFR_"
# Album folders the frame treats as its own today (top level, KFR_ prefix)
FOLDER_RE = re.compile(r"^KFR_[A-Za-z0-9_]+$")
# Root folder of the planned layout: WanderWall/<frame>/<album>
ROOT = "WanderWall"
# Where frames on 5.0.x keep their record; read until no frame writes it (PL-216)
REGISTRY_DIR = ".picframe/frames"
# A frame's own record, inside its frame folder, one level above its albums
FRAME_RECORD = ".frame.yaml"
REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
# Longest frame folder name; frame names are free text
FRAME_FOLDER_MAX = 60
# Longest folder name accepted from the cloud or a file (album or frame folder)
NAME_MAX = 100
_BAD_NAME_RE = re.compile(r"[\x00-\x1f\x7f/\\:]")


@dataclass(frozen=True)
class CloudPath:
    """An rclone remote spec split into its parts."""

    remote: str  # rclone remote name, e.g. "kfr_tkframe"
    path: str  # path inside the account, no leading or trailing "/"

    @property
    def parts(self) -> list[str]:
        """Path components ("" for the whole account gives [])."""
        return self.path.split("/") if self.path else []

    @property
    def folder(self) -> Optional[str]:
        """The album folder: the last component, whatever its name; None for the whole account."""
        return self.parts[-1] if self.parts else None

    @property
    def frame(self) -> Optional[str]:
        """The frame folder for WanderWall/<frame>/<album>; None for any other path."""
        p = self.parts
        return p[1] if len(p) == 3 and p[0] == ROOT else None

    @property
    def top_level(self) -> bool:
        """True for a folder directly at the top of the account (the 5.0.x layout)."""
        return len(self.parts) == 1


def parse_remote(spec: Optional[str]) -> Optional[CloudPath]:
    """
    Split an rclone remote spec into remote name and path; None if it isn't one.

    Reads both layouts: "koofr:KFR_trip" and "koofr:WanderWall/kframe/KFR_trip".
    Slashes at either end of the path are dropped ("koofr:/KFR_x/" is KFR_x), and
    folder names are taken as written (mnbframe's "kfr_mnbframe" stays lowercase).
    A local path ("/home/pi/…" or "~/…") or a bad remote name is not a remote.
    """
    if not spec or ":" not in spec or spec.startswith(("/", "~")):
        return None
    name, path = spec.split(":", 1)
    if not REMOTE_NAME_RE.match(name):
        return None
    return CloudPath(remote=name, path=path.strip("/"))


def account_root(remote: str) -> str:
    """The whole account of a remote ("koofr" → "koofr:")."""
    return f"{remote}:"


def album_remote(remote: str, folder: str) -> str:
    """Where an album folder lives: today at the top of the account ("koofr", "KFR_trip" → "koofr:KFR_trip")."""
    return f"{remote}:{folder}"


def frame_path(frame_folder: str) -> str:
    """A frame folder's path inside the account ("kframe" → "WanderWall/kframe")."""
    return f"{ROOT}/{frame_folder}"


def frame_album_remote(remote: str, frame_folder: str, folder: str) -> str:
    """Where an album lives in the frame's folder ("koofr", "kframe", "KFR_trip" → "koofr:WanderWall/kframe/KFR_trip")."""
    return f"{remote}:{ROOT}/{frame_folder}/{folder}"


def frame_album_path(frame_folder: str, folder: str) -> str:
    """The registry path of an album in the frame's folder ("kframe", "KFR_trip" → "WanderWall/kframe/KFR_trip")."""
    return f"{ROOT}/{frame_folder}/{folder}"


def registry_dir(remote: str) -> str:
    """The folder holding every frame's registry file."""
    return f"{remote}:{REGISTRY_DIR}"


def registry_file(remote: str, serial: str) -> str:
    """One frame's registry file."""
    return f"{remote}:{REGISTRY_DIR}/{serial}.yaml"


def frames_root(remote: str) -> str:
    """The folder holding every frame folder ("koofr" → "koofr:WanderWall")."""
    return f"{remote}:{ROOT}"


def frame_dir(remote: str, frame_folder: str) -> str:
    """One frame's folder ("koofr", "kframe" → "koofr:WanderWall/kframe")."""
    return f"{remote}:{ROOT}/{frame_folder}"


def frame_record(remote: str, frame_folder: str) -> str:
    """One frame's record ("koofr:WanderWall/kframe/.frame.yaml")."""
    return f"{remote}:{ROOT}/{frame_folder}/{FRAME_RECORD}"


def valid_folder_name(name: object) -> bool:
    """
    A folder name the frame accepts from the cloud or a file, whatever its prefix.

    1–NAME_MAX characters; no "/", "\\", ":" or control characters; no leading dot
    (so never "." or ".."); no spaces at either end.
    """
    return (isinstance(name, str) and 1 <= len(name) <= NAME_MAX and not name.startswith(".")
            and name == name.strip() and not _BAD_NAME_RE.search(name))


def valid_album_path(path: object) -> bool:
    """
    An album folder as the registry stores it: its path inside the account.

    Either one folder at the top ("KFR_trip", "LVRK", but never "WanderWall"
    itself) or WanderWall/<frame>/<album>.
    """
    if not isinstance(path, str):
        return False
    parts = path.split("/")
    if len(parts) == 1:
        return parts[0] != ROOT and valid_folder_name(parts[0])
    return len(parts) == 3 and parts[0] == ROOT and all(valid_folder_name(p) for p in parts[1:])


def album_folder(spec: Optional[str]) -> Optional[str]:
    """
    The album folder of one of the frame's own albums, as the registry stores it; None if none.

    Any name (PL-216): "kfr-mnbframe:LVRK" → "LVRK",
    "koofr:WanderWall/kframe/KFR_trip" → "WanderWall/kframe/KFR_trip".
    """
    cp = parse_remote(spec)
    return cp.path if cp is not None and valid_album_path(cp.path) else None


def album_display_name(path: str) -> str:
    """A name for an album folder with no name on record ("WanderWall/kf/KFR_big_trip" → "big trip")."""
    last = path.rsplit("/", 1)[-1]
    if last[:len(ALBUM_PREFIX)].upper() == ALBUM_PREFIX:
        last = last[len(ALBUM_PREFIX):]
    return last.replace("_", " ").strip() or path.rsplit("/", 1)[-1]


def raw_path(spec: Optional[str]) -> Optional[str]:
    """The path part of a remote spec exactly as stored ("koofr:/KFR_x" → "/KFR_x"); None without a ":"."""
    if not spec or ":" not in spec:
        return None
    return spec.split(":", 1)[1]


def remote_name(spec: str) -> str:
    """The remote name of a spec ("koofr:KFR_x" → "koofr"); the whole string if there's no ":"."""
    return spec.split(":", 1)[0]


def app_remote_path(spec: Optional[str]) -> Optional[str]:
    """
    The album's cloud path as /api/folders sends it to the app ("koofr:KFR_x" → "/KFR_x").

    The app joins it to the Koofr web URL and uses it as the upload destination.
    """
    path = raw_path(spec)
    if path is None:
        return None
    return path if path.startswith("/") else f"/{path}"


def new_album_folder(base: str, taken: set[str]) -> str:
    """
    KFR_<base>, or KFR_<base>_2, _3… so a new album never shares a cloud folder (PL-165).

    The Koofr account can be shared by several frames, and rclone mkdir succeeds
    on a folder that exists, so a plain KFR_<id> could be another frame's album.
    `taken` holds the folder names already in the cloud (compared case-insensitively);
    the chosen name is added to it.
    """
    base = re.sub(r"[^A-Za-z0-9_]", "_", base)[:60] or "album"
    lowered = {t.lower() for t in taken}
    folder, n = f"{ALBUM_PREFIX}{base}", 1
    while folder.lower() in lowered:
        n += 1
        folder = f"{ALBUM_PREFIX}{base}_{n}"
    taken.add(folder)
    return folder


def album_base(folder: str) -> str:
    """An album folder's name without its KFR_ prefix, any case ("kfr_mnbframe" → "mnbframe", "LVRK" → "LVRK")."""
    last = folder.rsplit("/", 1)[-1]
    return last[len(ALBUM_PREFIX):] if last[:len(ALBUM_PREFIX)].upper() == ALBUM_PREFIX else last


def kfr_name(folder: str) -> str:
    """
    The KFR_ name an album folder gets in the frame's folder (PL-218), before any _2:
    "kfr_mnbframe" → "KFR_mnbframe", "LVRK" → "KFR_LVRK", "KFR_trip" → "KFR_trip".
    """
    return new_album_folder(album_base(folder), set())


def frame_folder_name(frame_name: str) -> str:
    """
    A frame's folder name under WanderWall/ (used from PL-215 on).

    Letters, digits, "-" and "_" are kept, anything else becomes "_"; no leading
    dot or dash, at most FRAME_FOLDER_MAX characters. A name with nothing left
    gives "frame".
    """
    name = re.sub(r"[^A-Za-z0-9_-]", "_", frame_name.strip())
    name = name.lstrip("._-")[:FRAME_FOLDER_MAX].rstrip("_")
    return name or "frame"


def free_frame_folder(frame_name: str, taken: set[str]) -> str:
    """
    The frame's folder name, or with _2, _3… when another folder under WanderWall/ has it.

    `taken` holds the names already there (compared case-insensitively); the chosen name is added.
    """
    base = frame_folder_name(frame_name)
    lowered = {t.lower() for t in taken}
    folder, n = base, 1
    while folder.lower() in lowered:
        n += 1
        folder = f"{base}_{n}"
    taken.add(folder)
    return folder


def free_name(name: str, taken: set[str]) -> str:
    """`name`, or name_2, name_3… if a folder in `taken` has it (case-insensitive); the choice is added to `taken`."""
    lowered = {t.lower() for t in taken}
    folder, n = name, 1
    while folder.lower() in lowered:
        n += 1
        folder = f"{name}_{n}"
    taken.add(folder)
    return folder
