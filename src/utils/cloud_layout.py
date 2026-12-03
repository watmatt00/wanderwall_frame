"""
WanderWall - Where things live in the cloud (PL-214).

Every Koofr path the frame builds or reads goes through this module, so the
move to one `WanderWall/<frame>/` folder per frame (epic PL-212) changes one
place. An rclone remote spec is "<remote name>:<path inside the account>",
e.g. "kfr_tkframe:KFR_beach".

Today (5.0.x) albums sit at the top of the account as KFR_<id>, and the frame
registry sits in `.picframe/frames/`. This module builds exactly those paths.
`parse_remote` already understands the planned layout
(`WanderWall/<frame>/<album>`), so readers can be switched over before
anything moves; the rules for which folders count as albums stay as they are
until PL-216 (accept any album folder).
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
# Kept from v4: the Koofr account is shared by all frames, so this cloud path can't follow the rename
REGISTRY_DIR = ".picframe/frames"
REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
# Longest frame folder name; frame names are free text
FRAME_FOLDER_MAX = 60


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


def registry_dir(remote: str) -> str:
    """The folder holding every frame's registry file."""
    return f"{remote}:{REGISTRY_DIR}"


def registry_file(remote: str, serial: str) -> str:
    """One frame's registry file."""
    return f"{remote}:{REGISTRY_DIR}/{serial}.yaml"


def album_folder(spec: Optional[str]) -> Optional[str]:
    """
    The album folder the frame registry tracks for a remote spec, or None.

    Today's rule: a KFR_* folder at the top of the account ("koofr:KFR_trip" → "KFR_trip").
    """
    cp = parse_remote(spec)
    if cp is None or not cp.top_level or not FOLDER_RE.match(cp.path):
        return None
    return cp.path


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
