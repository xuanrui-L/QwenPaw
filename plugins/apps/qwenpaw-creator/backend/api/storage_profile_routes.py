# -*- coding: utf-8 -*-
"""Storage accounting, plus the on-demand sweep that frees settled history."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import ValidationError

from domain.errors import BadRequestError, ConflictError, NotFoundError
from schemas.storage import (
    HistoryReclaimRequest,
    HistoryReclaimResultData,
    StorageProfileData,
)
from services.media_files.task_scratch import project_storage_profile
from services.project_files.facade import CreatorFileServices
from services.project_files.storage_reclaim import reclaim_project_history
from services.project_files.store import ProjectNotFound
from services.runtime_files.atomic_store import atomic_replace_bytes
from utils.logger import setup_logger

from .dependencies import CreatorErrorRoute, project_file_services

logger = setup_logger("storage_profile_routes")

router = APIRouter(
    prefix="/storage",
    tags=["creator-storage"],
    route_class=CreatorErrorRoute,
)

PROFILE_TTL_ENV = "CREATOR_STORAGE_PROFILE_TTL_SECONDS"
DEFAULT_PROFILE_TTL_SECONDS = 300.0
SNAPSHOT_SCHEMA = 1
SNAPSHOT_RELATIVE = ("runtime", "storage-profile.json")

_profile_cache: dict[str, dict[bool, tuple[float, dict[str, Any]]]] = {}
_profile_generation: dict[str, int] = {}
_profile_known_roots: set[str] = set()
_profile_refresh_tasks: dict[tuple[str, bool], asyncio.Task] = {}
_profile_lock = threading.RLock()


def _profile_ttl_seconds() -> float:
    raw = os.environ.get(PROFILE_TTL_ENV, "").strip()
    try:
        return float(raw) if raw else DEFAULT_PROFILE_TTL_SECONDS
    except ValueError:
        return DEFAULT_PROFILE_TTL_SECONDS


def _snapshot_path(root: str) -> Path:
    return Path(root).joinpath(*SNAPSHOT_RELATIVE)


def _read_snapshot(
    root: str,
    include_orphans: bool,
) -> tuple[float, dict[str, Any]] | None:
    try:
        raw = json.loads(_snapshot_path(root).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("schema") != SNAPSHOT_SCHEMA:
        return None
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return None
    entry = entries.get("1" if include_orphans else "0")
    if not isinstance(entry, dict):
        return None
    generated = entry.get("generatedAt")
    profile = entry.get("profile")
    if not isinstance(generated, (int, float)) or isinstance(generated, bool):
        return None
    if not isinstance(profile, dict):
        return None
    return float(generated), profile


def _write_snapshot_locked(
    root: str,
    include_orphans: bool,
    generated: float,
    profile: dict[str, Any],
) -> None:
    path = _snapshot_path(root)
    entries: dict[str, Any] = {}
    try:
        existing = json.loads(path.read_text("utf-8"))
        if (
            isinstance(existing, dict)
            and existing.get("schema") == SNAPSHOT_SCHEMA
            and isinstance(existing.get("entries"), dict)
        ):
            entries = dict(existing["entries"])
    except (OSError, ValueError):
        pass
    entries["1" if include_orphans else "0"] = {
        "generatedAt": generated,
        "profile": profile,
    }
    payload = {"schema": SNAPSHOT_SCHEMA, "entries": entries}
    try:
        atomic_replace_bytes(
            path,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        )
    except OSError:
        logger.warning(
            "storage profile snapshot write failed: %s",
            path,
            exc_info=True,
        )


def _remove_snapshot(root: str) -> None:
    try:
        _snapshot_path(root).unlink(missing_ok=True)
    except OSError:
        pass


def _current_generation(root: str) -> int:
    with _profile_lock:
        return _profile_generation.get(root, 0)


def _cached_profile(
    root: str,
    include_orphans: bool,
) -> tuple[float, dict[str, Any]] | None:
    with _profile_lock:
        entry = _profile_cache.get(root, {}).get(include_orphans)
        if entry is not None:
            return entry
    snapshot = _read_snapshot(root, include_orphans)
    if snapshot is None:
        return None
    with _profile_lock:
        _profile_known_roots.add(root)
        entries = _profile_cache.setdefault(root, {})
        existing = entries.get(include_orphans)
        if existing is None or existing[0] < snapshot[0]:
            entries[include_orphans] = snapshot
            return snapshot
        return existing


def _store_profile(
    root: str,
    include_orphans: bool,
    generation: int,
    generated: float,
    profile: dict[str, Any],
) -> None:
    with _profile_lock:
        if _profile_generation.get(root, 0) != generation:
            return
        _profile_known_roots.add(root)
        _profile_cache.setdefault(root, {})[include_orphans] = (
            generated,
            profile,
        )
        _write_snapshot_locked(root, include_orphans, generated, profile)


def _compute_profile(
    root: str,
    services: CreatorFileServices,
    include_orphans: bool,
    generation: int | None,
) -> dict[str, Any]:
    profile = project_storage_profile(
        services,
        include_orphans=include_orphans,
    )
    if generation is not None:
        _store_profile(
            root,
            include_orphans,
            generation,
            time.time(),
            profile,
        )
    return profile


def invalidate_storage_profile_cache(root: str | None = None) -> None:
    if root is None:
        with _profile_lock:
            roots = (
                set(_profile_cache)
                | set(_profile_generation)
                | set(_profile_known_roots)
            )
            _profile_cache.clear()
        for item in roots:
            _invalidate_root(item)
        return
    _invalidate_root(str(root))


def _invalidate_root(root: str) -> None:
    with _profile_lock:
        _profile_cache.pop(root, None)
        _profile_generation[root] = _profile_generation.get(root, 0) + 1
    _remove_snapshot(root)


def _schedule_profile_refresh(
    root: str,
    services: CreatorFileServices,
    include_orphans: bool,
) -> None:
    key = (root, include_orphans)
    task = _profile_refresh_tasks.get(key)
    if task is not None and not task.done():
        return

    async def refresh() -> None:
        try:
            generation = _current_generation(root)
            await asyncio.to_thread(
                _compute_profile,
                root,
                services,
                include_orphans,
                generation,
            )
        except Exception:
            logger.warning(
                "storage profile background refresh failed: %s",
                root,
                exc_info=True,
            )
        finally:
            current = _profile_refresh_tasks.get(key)
            if current is asyncio.current_task():
                _profile_refresh_tasks.pop(key, None)

    _profile_refresh_tasks[key] = asyncio.create_task(refresh())


@router.get("/profile", response_model=StorageProfileData)
async def get_storage_profile(
    include_orphans: bool = Query(False, alias="includeOrphans"),
    services: CreatorFileServices = Depends(project_file_services),
) -> StorageProfileData:
    ttl = _profile_ttl_seconds()
    root = str(services.root)
    if ttl <= 0:
        profile = await asyncio.to_thread(
            project_storage_profile,
            services,
            include_orphans=include_orphans,
        )
        return StorageProfileData.model_validate(profile)

    cached = _cached_profile(root, include_orphans)
    if cached is not None:
        generated, profile = cached
        try:
            response = StorageProfileData.model_validate(profile)
        except ValidationError:
            logger.warning(
                "storage profile snapshot discarded (invalid): %s",
                root,
            )
            _invalidate_root(root)
        else:
            if time.time() - generated < ttl:
                return response
            _schedule_profile_refresh(root, services, include_orphans)
            return response

    generation = _current_generation(root)
    profile = await asyncio.to_thread(
        _compute_profile,
        root,
        services,
        include_orphans,
        generation,
    )
    return StorageProfileData.model_validate(profile)


@router.post(
    "/projects/{project_id}/reclaim-history",
    response_model=HistoryReclaimResultData,
)
async def reclaim_history(
    project_id: str,
    payload: HistoryReclaimRequest,
    services: CreatorFileServices = Depends(project_file_services),
) -> HistoryReclaimResultData:
    if not payload.confirm:
        raise BadRequestError("回收历史需要显式确认（confirm=true）")
    try:
        result = await asyncio.to_thread(
            reclaim_project_history,
            services,
            project_id,
        )
    except ProjectNotFound as exc:
        raise NotFoundError(str(exc)) from exc
    if result.history_kept:
        raise ConflictError("该项目已选择保留历史数据，未执行回收")
    invalidate_storage_profile_cache(str(services.root))
    return HistoryReclaimResultData.model_validate(
        {
            "projectId": result.project_id,
            "historyKept": result.history_kept,
            "confirmedAt": (
                result.confirmed_at.isoformat()
                if result.confirmed_at
                else None
            ),
            "removedTransactions": result.removed_transactions,
            "transactionBytes": result.transaction_bytes,
            "releasedFiles": result.released_files,
            "releasedBytes": result.released_bytes,
        },
    )
