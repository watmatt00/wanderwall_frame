"""
WanderWall - The frame's Koofr folder follows a frame rename (PL-217).

Renaming the frame (dashboard Settings or the app's PUT /api/v1/settings/frame-name)
renames WanderWall/<old> to WanderWall/<new> on Koofr's side, so the cloud stays
readable: one folder per frame, named after it. The rename of the frame itself
never waits for or depends on this; it runs in the background.

Steps: wait for a running sync, hold syncing off, move the folder (one Koofr
call, nothing re-uploaded; upload links follow, PL-212), point the registry
entries and every album's remote at the new folder, let syncing go, push the
frame record (it moved with the folder; it now carries the new name).

- The folder keeps its name when the new one is taken under WanderWall/ (another
  frame's, or any folder), differs only in case, or the cloud can't be reached.
- A failed move changes nothing. If repointing fails after the move, the folder
  is moved back.
- A rename cut short (power loss, API restart) is recorded in the local registry
  (`renaming`); finish_interrupted() at the next start points everything at
  wherever the frame's record is.
"""

import asyncio
import logging
from typing import Any, Optional

from src.config.settings import get_settings
from src.services import frame_registry
from src.services import source_manager as sources
from src.services.sync_service import sync_service
from src.utils import cloud_layout
from src.utils.rclone import rclone_move_dir

logger = logging.getLogger(__name__)

_lock: Optional[asyncio.Lock] = None
_tasks: set[asyncio.Task] = set()


def get_lock() -> asyncio.Lock:
    """One cloud folder move at a time: frame folder rename or album layout move (created on the running loop)."""
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


def schedule_rename() -> None:
    """From a rename route: rename the folder in the background; the route answers at once."""
    task = asyncio.get_running_loop().create_task(_run_logged())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def start() -> None:
    """At API start (after frame_registry.start): settle a rename cut short, in the background."""
    task = asyncio.get_running_loop().create_task(_finish_logged())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _finish_logged() -> None:
    """finish_interrupted, never raising into the event loop."""
    try:
        async with get_lock():
            await finish_interrupted()
    except Exception as e:
        logger.error(f"Couldn't settle an interrupted frame folder rename: {e}")


async def _run_logged() -> None:
    """rename_to_frame_name, never raising into the event loop."""
    try:
        result = await rename_to_frame_name()
        if result.get("reason"):
            logger.warning(f"Frame folder not renamed: {result['reason']}")
    except Exception as e:  # a background task must log, not vanish
        logger.error(f"Frame folder rename failed: {e}")


def _undo_point(remote: str, new: str, old: str) -> None:
    """After moving the folder back: registry entries back to <old>; album remotes too if any moved (logged, never raised)."""
    frame_registry.note_frame_folder(new, old)
    try:
        sources.source_manager.repoint_remotes(
            cloud_layout.frame_dir(remote, new) + "/", cloud_layout.frame_dir(remote, old) + "/")
    except Exception as e:
        logger.error(f"Couldn't point the albums back at {old}: {e}")


def _point_at(remote: str, old: str, new: str) -> None:
    """Registry entries, then album remotes, from WanderWall/<old>/ to WanderWall/<new>/ (both idempotent)."""
    frame_registry.note_frame_folder(old, new)
    sources.source_manager.repoint_remotes(
        cloud_layout.frame_dir(remote, old) + "/", cloud_layout.frame_dir(remote, new) + "/")


async def rename_to_frame_name() -> dict[str, Any]:
    """
    Rename this frame's folder under WanderWall/ to match the frame's current name.

    Returns:
        moved (bool), folder (the folder's name now, if known), from/to when moved,
        reason when it didn't move and should have
    """
    async with get_lock():
        name = get_settings().frame.name
        remote = await frame_registry._koofr_remote()
        if not remote:
            return {"moved": False, "folder": None}
        frames = await frame_registry.cloud_frames(remote)
        if frames is None:
            return {"moved": False, "folder": None, "reason": "Couldn't read the frame records in the cloud."}
        doc = frame_registry.local_doc()
        own = frames.get(doc["serial"]) if doc["serial"] else None
        old = own["frame_folder"] if own else None
        if not old:  # no folder yet: the next push creates it under the new name
            await frame_registry.push()
            return {"moved": False, "folder": frame_registry.local_doc()["frame_folder"]}
        new = cloud_layout.frame_folder_name(name)
        from src.services import layout_move_service  # imports this module
        if new.lower() != old.lower() and layout_move_service.is_open():
            await frame_registry.push()
            return {"moved": False, "folder": old,
                    "reason": "Albums are being moved to the new layout; rename the frame again after Confirm."}
        if new.lower() == old.lower():
            await frame_registry.push()
            return {"moved": False, "folder": old}
        taken = await frame_registry.rclone_list_dirs(cloud_layout.frames_root(remote))
        if taken is None:
            await frame_registry.push()
            return {"moved": False, "folder": old, "reason": "Couldn't list the WanderWall folder."}
        if new.lower() in {t.lower() for t in taken}:
            await frame_registry.push()
            return {"moved": False, "folder": old,
                    "reason": f"{cloud_layout.ROOT}/{new} already exists; the frame's folder stays {old}."}
        return await _move(remote, old, new)


async def _move(remote: str, old: str, new: str) -> dict[str, Any]:
    """Move WanderWall/<old> to WanderWall/<new> with syncing held off, then repoint (moved back on failure)."""
    try:
        async with sync_service.paused():
            frame_registry.set_renaming({"from": old, "to": new})
            result = await rclone_move_dir(cloud_layout.frame_dir(remote, old), cloud_layout.frame_dir(remote, new))
            if not result.success:
                frame_registry.set_renaming(None)
                return {"moved": False, "folder": old, "reason": f"Couldn't move the cloud folder: {result.error}"}
            try:
                _point_at(remote, old, new)
            except Exception as e:
                logger.error(f"Couldn't point the albums at {new}: {e}; moving the folder back")
                back = await rclone_move_dir(cloud_layout.frame_dir(remote, new), cloud_layout.frame_dir(remote, old))
                if back.success:
                    _undo_point(remote, new, old)
                    frame_registry.set_renaming(None)
                else:  # left recorded: finish_interrupted() sorts it out at the next start
                    logger.error(f"Couldn't move {new} back to {old}: {back.error}")
                return {"moved": False, "folder": old, "reason": f"Couldn't update the albums: {e}"}
            frame_registry.set_renaming(None)
            await frame_registry.rewrite_record(remote)
    except TimeoutError:
        return {"moved": False, "folder": old,
                "reason": "A sync was still running after 15 minutes; rename the frame again to retry."}
    logger.info(f"Frame folder renamed: {cloud_layout.ROOT}/{old} -> {cloud_layout.ROOT}/{new}")
    await frame_registry.push()
    return {"moved": True, "folder": new, "from": old, "to": new}


async def finish_interrupted() -> Optional[str]:
    """
    At API start: settle a rename that was cut short, by where the frame's record is now.

    Returns:
        The folder everything points at, or None if there was nothing to do or the
        cloud couldn't be read (then it's tried again at the next start)
    """
    renaming = frame_registry.local_doc()["renaming"]
    if not renaming:
        return None
    remote = await frame_registry._koofr_remote()
    frames = await frame_registry.cloud_frames(remote) if remote else None
    if frames is None:
        logger.warning("Interrupted frame folder rename: cloud not readable, trying again at the next start")
        return None
    own = frames.get(frame_registry.local_doc()["serial"] or "")
    at = own["frame_folder"] if own else None
    if at == renaming["to"]:
        _point_at(remote, renaming["from"], renaming["to"])
    elif at == renaming["from"]:
        _point_at(remote, renaming["to"], renaming["from"])
    else:  # moved by hand, or the record is gone: don't block new albums forever
        logger.error(f"Interrupted frame folder rename {renaming}: the frame's record is in {at}; "
                     "albums left pointing where they were")
        frame_registry.set_renaming(None)
        return None
    frame_registry.set_renaming(None)
    await frame_registry.rewrite_record(remote)
    logger.info(f"Interrupted frame folder rename settled: albums point at {cloud_layout.ROOT}/{at}")
    await frame_registry.push()
    return at
