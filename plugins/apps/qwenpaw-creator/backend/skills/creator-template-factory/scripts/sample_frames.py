#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sample frames from a reference video and tile them into contact sheets.

Content cloning is a reading task: the agent has to see what happens, what
is written on screen and how the shots relate. One frame per shot is too
sparse for that and 400 single images is too expensive to look at, so this
script exports an evenly spaced frame set and tiles it into grids. The
agent reads the grids in order (left to right, top to bottom) and opens
individual frames only where detail matters.

Frame file names carry the timestamp (``t012.5.jpg``) so a single image
never loses its place in the timeline.

Usage:
    sample_frames.py --from-analyze /tmp/tf/analyze.json --out /tmp/tf/frames
    sample_frames.py --video ref.mp4 --out ./frames --interval 2 --grid 3x4
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from shutil import which

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def resolve_ffmpeg() -> str:
    explicit = os.environ.get("CREATOR_FFMPEG_PATH", "").strip()
    if explicit:
        return explicit
    found = which("ffmpeg")
    if found:
        return found
    site_root = os.path.join(
        os.path.dirname(os.path.dirname(sys.executable)),
        "lib",
    )
    pattern = os.path.join(
        site_root,
        "python*",
        "site-packages",
        "imageio_ffmpeg",
        "binaries",
        "ffmpeg-*",
    )
    for candidate in sorted(glob.glob(pattern)):
        if os.access(candidate, os.X_OK):
            return candidate
    return ""


def probe_duration(ffmpeg: str, path: str) -> float:
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", path],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    match = _DURATION_RE.search(result.stderr)
    if not match:
        return 0.0
    return (
        int(match.group(1)) * 3600
        + int(match.group(2)) * 60
        + float(match.group(3))
    )


def parse_grid(value: str) -> tuple:
    match = re.fullmatch(r"(\d{1,2})x(\d{1,2})", (value or "").strip())
    if not match:
        raise SystemExit(f"--grid 需要形如 3x4，收到 {value!r}")
    columns, rows = int(match.group(1)), int(match.group(2))
    if columns * rows < 1:
        raise SystemExit("--grid 至少 1 格")
    return columns, rows


def export_frame(
    ffmpeg: str,
    video: str,
    seconds: float,
    target: str,
    width: int,
) -> bool:
    try:
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{seconds}",
                "-i",
                video,
                "-frames:v",
                "1",
                "-vf",
                f"scale={width}:-2",
                "-q:v",
                "3",
                target,
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=90,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return os.path.isfile(target) and os.path.getsize(target) > 0


def build_sheet(
    ffmpeg: str,
    frames: list,
    target: str,
    columns: int,
    rows: int,
    work_dir: str,
    padding: int,
) -> bool:
    """Tile a group of frames; ffmpeg numbering needs a contiguous copy."""
    tile_dir = os.path.join(work_dir, ".tile")
    if os.path.isdir(tile_dir):
        shutil.rmtree(tile_dir, ignore_errors=True)
    os.makedirs(tile_dir, exist_ok=True)
    for index, frame in enumerate(frames):
        shutil.copyfile(frame, os.path.join(tile_dir, f"{index:03d}.jpg"))
    try:
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                os.path.join(tile_dir, "%03d.jpg"),
                "-frames:v",
                "1",
                "-vf",
                (
                    f"tile={columns}x{rows}:padding={padding}:"
                    f"margin={padding}:color=black"
                ),
                "-q:v",
                "3",
                target,
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=180,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        shutil.rmtree(tile_dir, ignore_errors=True)
    return os.path.isfile(target) and os.path.getsize(target) > 0


def frame_name(seconds: float) -> str:
    return f"t{seconds:07.2f}.jpg"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="frame sampling + contact sheets",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-analyze", help="analyze_reference.py report")
    source.add_argument("--video", help="video file to sample")
    parser.add_argument("--out", required=True)
    parser.add_argument(
        "--interval",
        type=float,
        default=0.0,
        help="seconds between frames; 0 = derive from duration",
    )
    parser.add_argument("--max-frames", type=int, default=96)
    parser.add_argument("--grid", default="3x4")
    parser.add_argument("--width", type=int, default=384)
    parser.add_argument("--padding", type=int, default=4)
    parser.add_argument(
        "--start-end",
        default="",
        help="analyze only this span, e.g. 12.5,96.0",
    )
    args = parser.parse_args()

    ffmpeg = resolve_ffmpeg()
    if not ffmpeg:
        raise SystemExit("找不到 ffmpeg；请设置 CREATOR_FFMPEG_PATH")

    video = args.video or ""
    report: dict = {}
    if args.from_analyze:
        with open(args.from_analyze, encoding="utf-8") as handle:
            report = json.load(handle)
        video = str(report.get("mediaPath") or "")
    video = os.path.abspath(video)
    if not video or not os.path.isfile(video):
        raise SystemExit(f"视频不可读: {video}")

    duration = float(report.get("durationSeconds") or 0.0) or probe_duration(
        ffmpeg,
        video,
    )
    if duration <= 0:
        raise SystemExit(f"读不出时长: {video}")

    start, end = 0.0, duration
    if args.start_end:
        parts = [value for value in args.start_end.split(",") if value.strip()]
        try:
            start, end = (float(parts[0]), float(parts[1]))
        except (ValueError, IndexError):
            raise SystemExit(
                f"--start-end 需要两个秒数，如 30,60；收到 {args.start_end!r}",
            )
        # A span past the end of the file silently exports nothing, which
        # reads as "the video has no frames" instead of a typo.
        start = max(0.0, min(start, duration - 0.1))
        end = max(start + 0.1, min(end, duration))
    span = max(0.5, end - start)
    interval = float(args.interval) or max(
        0.5,
        min(2.0, span / max(1, args.max_frames)),
    )
    count = min(args.max_frames, max(1, int(span / interval) + 1))
    # Center each sample inside its slot: sampling exactly on a cut catches
    # the outgoing frame and reads as a duplicated shot.
    stamps = [
        round(min(end - 0.05, start + interval * (index + 0.5)), 2)
        for index in range(count)
    ]

    os.makedirs(args.out, exist_ok=True)
    # A re-run with a different interval must not leave stale sheets behind:
    # downstream ingest globs sheet-*.jpg, so leftovers from an earlier run
    # would be published as if they belonged to this sampling.
    for stale in glob.glob(os.path.join(args.out, "sheet-*.jpg")) + glob.glob(
        os.path.join(args.out, "t*.jpg"),
    ):
        os.remove(stale)
    columns, rows = parse_grid(args.grid)
    per_sheet = columns * rows
    frames = []
    for stamp in stamps:
        target = os.path.join(args.out, frame_name(stamp))
        if export_frame(ffmpeg, video, stamp, target, args.width):
            frames.append({"seconds": stamp, "path": target})
    if not frames:
        print(json.dumps({"ok": False, "error": "一帧都没抽出来"}))
        return 1

    sheets = []
    for index in range(0, len(frames), per_sheet):
        group = frames[index : index + per_sheet]
        target = os.path.join(
            args.out,
            f"sheet-{index // per_sheet:02d}.jpg",
        )
        if not build_sheet(
            ffmpeg,
            [item["path"] for item in group],
            target,
            columns,
            rows,
            args.out,
            args.padding,
        ):
            continue
        sheets.append(
            {
                "path": target,
                "columns": columns,
                "rows": rows,
                "cells": [item["seconds"] for item in group],
            },
        )

    payload = {
        "ok": bool(sheets),
        "video": video,
        "durationSeconds": round(duration, 2),
        "analyzedSpan": [round(start, 2), round(end, 2)],
        "intervalSeconds": round(interval, 2),
        "frameCount": len(frames),
        "grid": args.grid,
        "readingOrder": "left to right, top to bottom",
        "frames": frames,
        "sheets": sheets,
        "note": (
            "先按顺序看 sheet 图读剧情/字幕/镜头，再单开 t*.jpg 看细节；"
            "帧文件名里的数字就是秒数。"
        ),
    }
    index_path = os.path.join(args.out, "frames.json")
    with open(index_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    payload["indexPath"] = index_path
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
