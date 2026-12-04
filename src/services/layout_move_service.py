"""
WanderWall - "Move albums to new layout" (Phase B, PL-218).

Moves the frame's albums that still sit at the top of the Koofr account into
its own folder, WanderWall/<frame>/, naming each KFR_<name> on the way
(`kfr_mnbframe` → `KFR_mnbframe`, `LVRK` → `KFR_LVRK`, `KFR_trip` stays). Koofr
moves each folder on its side: nothing is re-uploaded, upload links follow
(PL-212), local photos and folders are never touched, so the album showing
keeps showing and the next sync transfers nothing.

Run (dashboard Albums tab, button): a copy of sources.yaml is saved first, then
with syncing held off, album by album: pick a free name in the frame's folder,
move, point the album (sources.yaml) and the frame's list at it. Stops at the
first failure. Each step is written to a journal (`~/.wanderwall/layout_move.yaml`)
before and after it runs.

Then the person checks the frame and presses Confirm within ROLLBACK_MINUTES.
Not confirmed in time (or Undo pressed) → every moved folder is moved back and
the albums point where they did. The API, or the Pi, restarting mid-run or with
the window open, rolls back at the next start once the deadline has passed
(a run cut short rolls back at once).
"""

import asyncio
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

from src.services import frame_folder_service, frame_registry
from src.services import source_manager as sources
from src.services.sync_service import sync_service
from src.utils import cloud_layout
from src.utils.rclone import rclone_move_dir

logger = logging.getLogger(__name__)

JOURNAL_PATH = Path.home() / ".wanderwall" / "layout_move.yaml"
ROLLBACK_MINUTES = 10
# Journal states: running → waiting (for Confirm) → confirmed | rolled_back
#                 (rolling_back in between; failed: rollback couldn't move everything back)
OPEN_STATES = ("running", "waiting", "rolling_back")

_tasks: set[asyncio.Task] = set()
_timer: Optional[asyncio.Task] = None


class LayoutMoveError(Exception):
    """A move that can't start (nothing to move, another in progress, cloud unreachable)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# --- journal -------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def load() -> Optional[dict[str, Any]]:
    """The last move's journal, or None."""
    if not JOURNAL_PATH.exists():
        return None
    try:
        data = yaml.safe_load(JOURNAL_PATH.read_text())
    except (OSError, yaml.YAMLError) as e:
        logger.error(f"Couldn't read {JOURNAL_PATH}: {e}")
        return None
    return data if isinstance(data, dict) and isinstance(data.get("albums"), list) else None


def _save(doc: dict[str, Any]) -> None:
    """Write the journal atomically, owner-only."""
    JOURNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = JOURNAL_PATH.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(doc, sort_keys=False, default_flow_style=False))
    os.chmod(tmp, 0o600)
    tmp.replace(JOURNAL_PATH)


def is_open() -> bool:
    """A move is running or waiting for Confirm (frame folder renames wait for it)."""
    doc = load()
    return bool(doc) and doc.get("state") in OPEN_STATES


# --- what would move -----------------------------------------------------------------

def _candidates(remote: str) -> dict[str, list[str]]:
    """This frame's albums at the top of `remote`'s account: {folder: [album ids]}."""
    found: dict[str, list[str]] = {}
    for source in sources.source_manager.list_sources():
        cp = cloud_layout.parse_remote(source.rclone_remote)
        if cp is None or cp.remote != remote or not cp.top_level or not cloud_layout.valid_album_path(cp.path):
            continue
        found.setdefault(cp.path, []).append(source.id)
    return found


async def _frame_folder(remote: str) -> Optional[str]:
    """The frame's folder on this account, once its record is there (as for new albums)."""
    return await asyncio.to_thread(frame_registry.frame_folder_for_new_albums, remote)


async def preview() -> dict[str, Any]:
    """
    What the button would do, for the card: the albums and the folder each moves to.

    Returns:
        available (bool), reason when not, frame_folder, albums [{ids, names, from, to}], journal
    """
    journal = public(load())
    remote = await frame_registry._koofr_remote()
    if not remote:
        return {"available": False, "reason": "No Koofr account is set up.", "albums": [], "journal": journal}
    folder = await _frame_folder(remote)
    if not folder:
        return {"available": False, "albums": [], "journal": journal,
                "reason": "This frame has no folder in the cloud yet (it gets one at its next check-in)."}
    found = _candidates(remote)
    if not found:
        return {"available": False, "frame_folder": folder, "albums": [], "journal": journal,
                "reason": f"Every album is already in {cloud_layout.frame_path(folder)}."}
    taken = await frame_registry.rclone_list_dirs(cloud_layout.frame_dir(remote, folder))
    if taken is None:
        return {"available": False, "frame_folder": folder, "albums": [], "journal": journal,
                "reason": "Couldn't list this frame's cloud folder."}
    plan = _plan(found, set(taken), folder)
    names = {s.id: s.name for s in sources.source_manager.list_sources()}
    return {"available": not is_open(), "frame_folder": folder, "journal": journal,
            "reason": "A move is waiting for Confirm." if is_open() else None,
            "albums": [{**p, "names": [names.get(i, i) for i in p["ids"]]} for p in plan]}


def _plan(found: dict[str, list[str]], taken: set[str], frame_folder: str) -> list[dict[str, Any]]:
    """Each folder's target: WanderWall/<frame>/KFR_<name>, `_2`… if a folder there has it."""
    plan = []
    for folder in sorted(found, key=str.lower):
        base = folder[len(cloud_layout.ALBUM_PREFIX):] if folder.upper().startswith(cloud_layout.ALBUM_PREFIX) else folder
        name = cloud_layout.new_album_folder(base, taken)
        plan.append({"ids": found[folder], "from": folder, "to": cloud_layout.frame_album_path(frame_folder, name)})
    return plan


# --- run -----------------------------------------------------------------------------

def _repoint(remote: str, ids: list[str], old: str, new: str) -> None:
    """Album ids still on `old` now point at `new` (sources.yaml), and the frame's list follows."""
    frame_registry.note_moved(old, new)
    for album_id in ids:
        source = sources.source_manager.get_source(album_id)
        cp = cloud_layout.parse_remote(source.rclone_remote) if source is not None else None
        if cp is not None and cp.remote == remote and cp.path == old:
            source.rclone_remote = cloud_layout.album_remote(remote, new)
            sources.source_manager.update_source(source)


def _snapshot() -> Optional[str]:
    """Copy sources.yaml next to itself before the move; returns the copy's path."""
    path = Path(sources.source_manager._path)
    if not path.exists():
        return None
    copy = path.with_name(f"sources.yaml.before-layout-move-{_now().strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, copy)
    os.chmod(copy, 0o600)
    return str(copy)


async def start() -> dict[str, Any]:
    """
    Move every top-level album into the frame's folder, then wait for Confirm.

    Raises:
        LayoutMoveError: nothing to move, a move already open, or the cloud unreachable
    """
    async with frame_folder_service.get_lock():
        if is_open():
            raise LayoutMoveError("A move is already running or waiting for Confirm.")
        view = await preview()
        if not view["available"]:
            raise LayoutMoveError(view.get("reason") or "Nothing to move.")
        remote = await frame_registry._koofr_remote()
        doc = {
            "state": "running", "remote": remote, "frame_folder": view["frame_folder"],
            "started": _now().isoformat(), "deadline": None, "snapshot": _snapshot(), "error": None,
            "albums": [{"ids": p["ids"], "names": p["names"], "from": p["from"], "to": p["to"],
                        "status": "pending", "error": None} for p in view["albums"]],
        }
        _save(doc)
        try:
            async with sync_service.paused():
                for album in doc["albums"]:
                    album["status"] = "moving"
                    _save(doc)
                    result = await rclone_move_dir(cloud_layout.album_remote(remote, album["from"]),
                                                   cloud_layout.album_remote(remote, album["to"]))
                    if not result.success:
                        album.update(status="failed", error=result.error or "move failed")
                        doc["error"] = f"{album['from']}: {album['error']}"
                        _save(doc)
                        break
                    album["status"] = "moved"  # recorded before repointing: a rollback moves it back
                    _save(doc)
                    try:
                        _repoint(remote, album["ids"], album["from"], album["to"])
                    except Exception as e:
                        album["error"] = f"moved, but the album couldn't be updated: {e}"
                        doc["error"] = f"{album['from']}: {album['error']}"
                        _save(doc)
                        break
                    logger.info(f"Layout move: {album['from']} -> {album['to']}")
        except TimeoutError:
            doc["error"] = "A sync was still running after 15 minutes."
        for album in doc["albums"]:
            if album["status"] == "pending":
                album["status"] = "not_moved"
        doc["state"] = "waiting"
        doc["deadline"] = (_now() + timedelta(minutes=ROLLBACK_MINUTES)).isoformat()
        _save(doc)
        # The cloud record still names the old paths; push() alone would merge them back
        await frame_registry.rewrite_record(remote)
    await frame_registry.push()
    _arm_timer()
    return public(doc)


async def begin() -> None:
    """
    From the dashboard: check the move can start, then run it in the background
    (the card follows it through the journal).

    Raises:
        LayoutMoveError: as for start(), before anything moves
    """
    if is_open():
        raise LayoutMoveError("A move is already running or waiting for Confirm.")
    view = await preview()
    if not view["available"]:
        raise LayoutMoveError(view.get("reason") or "Nothing to move.")
    task = asyncio.get_running_loop().create_task(_start_logged())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _start_logged() -> None:
    try:
        await start()
    except LayoutMoveError as e:
        logger.warning(f"Layout move didn't start: {e.message}")
    except Exception as e:
        logger.error(f"Layout move failed: {e}")


async def confirm() -> dict[str, Any]:
    """Keep the move: the rollback timer is cancelled."""
    async with frame_folder_service.get_lock():
        doc = load()
        if not doc or doc.get("state") != "waiting":
            raise LayoutMoveError("No move is waiting for Confirm.")
        doc["state"] = "confirmed"
        doc["confirmed"] = _now().isoformat()
        _save(doc)
    _cancel_timer()
    logger.info("Layout move confirmed")
    return public(doc)


async def undo(reason: str = "Undo pressed") -> dict[str, Any]:
    """Move every moved folder back and point the albums where they were."""
    async with frame_folder_service.get_lock():
        doc = load()
        if not doc or doc.get("state") not in OPEN_STATES:
            raise LayoutMoveError("No move to undo.")
        try:
            await _rollback(doc, reason)
        except TimeoutError:  # journal stays rolling_back: the next start finishes it
            raise LayoutMoveError("A sync was still running after 15 minutes; press Undo again.")
    _cancel_timer()
    await frame_registry.push()
    return public(doc)


async def _rollback(doc: dict[str, Any], reason: str) -> None:
    """Undo the journal's moves, last first (holds syncing off). Records the result in the journal."""
    logger.warning(f"Layout move rollback: {reason}")
    doc["state"] = "rolling_back"
    doc["rollback_reason"] = reason
    _save(doc)
    remote = doc["remote"]
    left = []
    async with sync_service.paused():
        for album in reversed(doc["albums"]):
            if album["status"] not in ("moved", "moving"):
                continue
            if album["status"] == "moving":  # cut short mid-move: is it there?
                there = await frame_registry.rclone_list_dirs(cloud_layout.frame_dir(remote, doc["frame_folder"]))
                if there is None:
                    left.append(album["from"])
                    continue
                if album["to"].rsplit("/", 1)[-1] not in there:
                    album["status"] = "undone"
                    _save(doc)
                    continue
            back = await rclone_move_dir(cloud_layout.album_remote(remote, album["to"]),
                                         cloud_layout.album_remote(remote, album["from"]))
            if not back.success:
                album["error"] = f"couldn't move back: {back.error}"
                left.append(album["from"])
                _save(doc)
                continue
            _repoint(remote, album["ids"], album["to"], album["from"])
            album["status"] = "undone"
            _save(doc)
    doc["state"] = "failed" if left else "rolled_back"
    doc["rolled_back"] = _now().isoformat()
    if left:
        doc["error"] = f"Couldn't move back: {', '.join(left)}. The albums still point at the new folders."
        logger.error(doc["error"])
    _save(doc)
    await frame_registry.rewrite_record(remote)


def public(doc: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The journal as the dashboard shows it."""
    if not doc:
        return None
    keys = ("state", "frame_folder", "started", "deadline", "confirmed", "rolled_back", "rollback_reason", "error")
    return {**{k: doc.get(k) for k in keys},
            "albums": [{k: a.get(k) for k in ("names", "from", "to", "status", "error")} for a in doc["albums"]]}


# --- automatic rollback --------------------------------------------------------------

def _deadline(doc: dict[str, Any]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(doc["deadline"]) if doc.get("deadline") else None
    except (TypeError, ValueError):
        return None


def _arm_timer() -> None:
    """Roll back at the journal's deadline unless confirmed by then."""
    global _timer
    _cancel_timer()
    _timer = asyncio.get_running_loop().create_task(_rollback_when_due())


def _cancel_timer() -> None:
    global _timer
    if _timer is not None and not _timer.done() and _timer is not asyncio.current_task():
        _timer.cancel()
    _timer = None


async def _rollback_when_due() -> None:
    """Sleep to the deadline, then roll back if still waiting (logged, never raised)."""
    try:
        doc = load()
        deadline = _deadline(doc) if doc else None
        if deadline is not None:
            await asyncio.sleep(max(0.0, (deadline - _now()).total_seconds()))
        async with frame_folder_service.get_lock():
            doc = load()
            if doc and doc.get("state") == "waiting":
                await _rollback(doc, f"not confirmed within {ROLLBACK_MINUTES} minutes")
            else:
                return
        await frame_registry.push()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"Layout move automatic rollback failed: {e}")


async def settle_at_start() -> Optional[str]:
    """
    At API start: a run cut short rolls back now; a waiting move rolls back at its
    deadline (now, if it has passed). Returns the journal's state after this.
    """
    doc = load()
    if not doc or doc.get("state") not in OPEN_STATES:
        return doc.get("state") if doc else None
    if doc["state"] in ("running", "rolling_back"):
        async with frame_folder_service.get_lock():
            await _rollback(doc, "the frame restarted during the move")
        await frame_registry.push()
        return doc["state"]
    deadline = _deadline(doc)
    if deadline is None or deadline <= _now():
        async with frame_folder_service.get_lock():
            await _rollback(doc, f"not confirmed within {ROLLBACK_MINUTES} minutes (frame restarted)")
        await frame_registry.push()
        return doc["state"]
    _arm_timer()
    return "waiting"


def start_background() -> None:
    """From the API's start-up: settle_at_start in the background."""
    task = asyncio.get_running_loop().create_task(_settle_logged())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _settle_logged() -> None:
    try:
        await settle_at_start()
    except Exception as e:
        logger.error(f"Couldn't settle the layout move at start: {e}")
