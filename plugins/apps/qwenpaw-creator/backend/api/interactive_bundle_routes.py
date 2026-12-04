# -*- coding: utf-8 -*-
"""Interactive-bundle HTTP surface: export a branching project.

A branching project's deliverable is a self-hosted interactive zip
(player + manifest + per-branch segments), never a single mp4. Assembly
fails closed (409) until every reachable branch has its final cut — the
same gate the work graph exposes as the bundle node.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import threading
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, Callable
from uuid import uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from domain.errors import ConflictError, NotFoundError
from domain.enums import TaskStatus
from services.media_files.interactive_bundle import (
    InteractiveBundleError,
    InteractiveBundlePlan,
    _clip_graphemes,
    plan_interactive_bundle,
    write_interactive_bundle,
)
from services.project_files.assets import AssetFileError, AssetFileStore
from services.project_files.facade import CreatorFileServices
from services.project_files.models import Project
from services.project_files.store import ProjectNotFound
from services.runtime_files.execution_store import ProjectExecutionStore
from services.run_review.media_review import active_media_review_slots

from .content_disposition import attachment_content_disposition
from .dependencies import CreatorErrorRoute, project_file_services

router = APIRouter(
    prefix="/projects/{project_id}",
    tags=["interactive-bundle"],
    route_class=CreatorErrorRoute,
)

# A package holds every reachable branch, so its peak is the whole set of
# segments. Serialized by design: two exports in flight would double it.
_EXPORT_GATE = threading.BoundedSemaphore(1)
_COPY_CHUNK_BYTES = 1024 * 1024

#: Characters that would break a download filename across browsers/OSes, or
#: corrupt it through a URL (``#``/``%``).
_UNSAFE_NAME_CHARS = re.compile(r'[\\/:*?"<>|#%\x00-\x1f]')
# Windows rejects these stems outright, even with an extension (CON.zip).
_WINDOWS_RESERVED = re.compile(
    r"^(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])$",
    re.IGNORECASE,
)
#: Cap so a pathological project name cannot blow past the header limit.
_DISPLAY_STEM_MAX_LEN = 80


def _display_stem(project: Project) -> str:
    """Human-readable archive base: the project name, filesystem-safe.

    Mirrors the frontend ``safeFileName`` rule (NFKC, illegal chars to a
    space, whitespace runs collapsed, single spaces kept) so the two never
    disagree. Falls back to the (opaque) project id when the name is blank.
    """

    raw = (
        unicodedata.normalize("NFKC", (project.name or "").strip())
        or project.project_id
    )
    stem = re.sub(r"\s+", " ", _UNSAFE_NAME_CHARS.sub(" ", raw)).strip(" ._")
    stem = _clip_graphemes(stem, _DISPLAY_STEM_MAX_LEN).strip(" ._")
    if not stem:
        return project.project_id
    return f"_{stem}" if _WINDOWS_RESERVED.match(stem) else stem


def _artifact_readers(
    project: Project,
    store: AssetFileStore,
) -> tuple[Callable[[str], bytes], Callable[[str, BinaryIO], None]]:
    """Build the two ways export reads an Asset: whole, or straight to a sink.

    Both verify size plus sha256 through ``open_verified``, and both run the
    ffprobe gate on the stored bytes -- metadata is editable, the file is not.
    """

    files_by_id = project.assets.files_by_id

    def _indexed(file_id: str):
        indexed = files_by_id.get(file_id)
        if indexed is None:
            raise InteractiveBundleError(
                f"segment file {file_id!r} is not indexed",
            )
        return indexed

    def _probe(stream: BinaryIO, file_id: str) -> None:
        # Probe the exported bytes; metadata is editable.
        # pylint: disable=too-many-nested-blocks
        try:
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration:stream=codec_type,width,height",
                    "-of",
                    "json",
                    "pipe:0",
                ],
                stdin=stream,
                capture_output=True,
                timeout=30,
                check=True,
            )
            info = json.loads(probe.stdout)
            duration = float(info.get("format", {}).get("duration", 0))
            if duration <= 0 or not any(
                v.get("codec_type") == "video"
                and v.get("width", 0) > 0
                and v.get("height", 0) > 0
                for v in info.get("streams", [])
            ):
                raise ValueError("no playable video stream")
            for timeline in project.timelines.items.values():
                slot = project.assets.artifact_slots_by_id.get(
                    f"timeline:{timeline.timeline_id}:render",
                )
                version = (
                    project.assets.artifact_versions_by_id.get(
                        slot.selected_version_id or "",
                    )
                    if slot
                    else None
                )
                if version and version.file_id == file_id:
                    for element in timeline.elements_by_id.values():
                        if (
                            element.enabled
                            and element.creation.type == "interaction"
                            and element.span.start_tick
                            / timeline.ticks_per_second
                            > duration + 0.05
                        ):
                            raise ValueError(
                                f"{timeline.timeline_id}: interaction "
                                "time exceeds actual video duration "
                                f"{duration:.3f}s",
                            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise InteractiveBundleError(
                f"Invalid segment {file_id}: {exc}",
            ) from exc
        finally:
            # The child read through the shared descriptor; rewind for us.
            stream.seek(0)

    def read_artifact_file(file_id: str) -> bytes:
        indexed = _indexed(file_id)
        with store.open_verified(indexed) as stream:
            if indexed.media_type == "video/mp4":
                _probe(stream, file_id)
            return stream.read()

    def copy_artifact_file(file_id: str, sink: BinaryIO) -> None:
        indexed = _indexed(file_id)
        with store.open_verified(indexed) as stream:
            if indexed.media_type == "video/mp4":
                _probe(stream, file_id)
            shutil.copyfileobj(stream, sink, _COPY_CHUNK_BYTES)

    return read_artifact_file, copy_artifact_file


def _plan_locked(
    project_id: str,
    services: CreatorFileServices,
) -> tuple[Project, InteractiveBundlePlan]:
    """Decide what ships, from one stable snapshot.

    Only this part needs the lifecycle lock: it reads Project state and the
    small authored documents. The media itself is streamed later, and each
    file is re-verified against its recorded checksum, so a concurrent edit
    cannot silently change what ships.
    """

    try:
        snapshot = services.projects.read(project_id)
    except ProjectNotFound as exc:
        raise NotFoundError(str(exc)) from exc
    if services.reviews.all_pending(project_id):
        raise ConflictError(
            "Approve or reject pending changes before exporting "
            "the interactive bundle",
        )
    if any(
        task.status in {TaskStatus.QUEUED, TaskStatus.RUNNING}
        for task in ProjectExecutionStore(services.root).list_tasks(project_id)
    ) or active_media_review_slots(project_id):
        raise ConflictError(
            "Wait for generation and media review to finish "
            "before exporting the interactive bundle",
        )
    project = snapshot.project
    read_artifact_file, _ = _artifact_readers(
        project,
        AssetFileStore(services.projects.project_root(project_id)),
    )
    try:
        plan = plan_interactive_bundle(
            project,
            read_artifact_file=read_artifact_file,
        )
    except InteractiveBundleError as exc:
        raise ConflictError(str(exc)) from exc
    return project, plan


def _assemble(
    project_id: str,
    services: CreatorFileServices,
) -> tuple[int, Iterator[bytes], str]:
    """Plan under the lock, then stream the package onto the data root.

    Returns the archive size, a chunk iterator and the readable archive base
    name (project name) -- the same streaming contract as the project export:
    only one segment is ever held in memory, and the exact size lets the
    download UI show real progress. The file lands in ``exports/`` rather than
    in the system temp directory because the startup disk GC reaps stale files
    there if the process dies mid-download.
    """

    with _EXPORT_GATE:
        with services.projects.lifecycle_lock(project_id):
            project, plan = _plan_locked(project_id, services)
        read_artifact_file, copy_artifact_file = _artifact_readers(
            project,
            AssetFileStore(services.projects.project_root(project_id)),
        )
        export_root = services.projects.root / "exports"
        export_root.mkdir(parents=True, exist_ok=True)
        # The archive carries every private media file of a Project, so it must
        # not be readable by other local accounts while it waits to be
        # downloaded: mkdir's mode passes through umask and open("wb") defaults
        # to 0644, which on a shared data root would let anyone with a path
        # into it copy the whole cut. Both are set explicitly instead.
        os.chmod(export_root, 0o700)
        archive_path = (
            export_root / f"{project_id}-interactive-{uuid4().hex}.zip"
        )
        written = False
        try:
            descriptor = os.open(
                archive_path,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                0o600,
            )
            with os.fdopen(descriptor, "wb") as handle:
                write_interactive_bundle(
                    plan,
                    handle,
                    read_artifact_file=read_artifact_file,
                    copy_artifact_file=copy_artifact_file,
                )
            written = True
        except (InteractiveBundleError, AssetFileError) as exc:
            raise ConflictError(str(exc)) from exc
        finally:
            if not written:
                archive_path.unlink(missing_ok=True)
        return (
            archive_path.stat().st_size,
            _stream_package(archive_path),
            _display_stem(project),
        )


def _stream_package(archive_path: Path) -> Iterator[bytes]:
    """Yield the finished package, then drop it: the file is scratch."""

    try:
        with archive_path.open("rb") as handle:
            while chunk := handle.read(_COPY_CHUNK_BYTES):
                yield chunk
    finally:
        archive_path.unlink(missing_ok=True)


@router.get("/interactive-bundle")
async def export_interactive_bundle(
    project_id: str,
    services: CreatorFileServices = Depends(project_file_services),
) -> StreamingResponse:
    archive_size, archive_chunks, display_stem = await asyncio.to_thread(
        _assemble,
        project_id,
        services,
    )
    # The server owns the download name (attachment_content_disposition);
    # the client reads it back rather than re-deriving a divergent rule.
    return StreamingResponse(
        content=archive_chunks,
        media_type="application/zip",
        headers={
            "Content-Disposition": attachment_content_disposition(
                f"{display_stem}.zip",
            ),
            "Content-Length": str(archive_size),
        },
    )
