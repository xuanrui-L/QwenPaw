#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Measure a reference video and cut it into template-sized windows.

Second stage of the template factory. A replica template needs a source
clip that fits one edit-model call, so the long reference video is cut at
real shot boundaries instead of being chopped mid-motion. Everything is
kept under ``--work`` because the chosen clip becomes the template asset.

Only ffmpeg is required: cut points come from decoded pixels, duration and
canvas from the ffmpeg banner. Nothing here guesses style.

Usage:
    analyze_reference.py --bvid BV1xx --work /tmp/tf-1
    analyze_reference.py --file ref.mp4 --work /tmp/tf-1
    analyze_reference.py --bvid BV1xx --edit-model wan3.0-video
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from shutil import which

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)
_CUT_PTS_RE = re.compile(r"pts_time:([\d.]+)")
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_SIZE_RE = re.compile(r"(\d{2,5})x(\d{2,5})")
_BVID_RE = re.compile(r"BV[0-9A-Za-z]{10}")
_AUDIO_RE = re.compile(r"Audio:\s*([A-Za-z0-9_.-]+)")
_SILENCE_START_RE = re.compile(r"silence_start:\s*([\d.]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([\d.]+)")

# Mirrors models/video_capabilities.py: a template's source clip must fit
# one edit call, otherwise the replica pipeline splits it and the "one
# continuous scene" promise quietly breaks.
EDIT_MODEL_MAX_SECONDS = {
    "happywan-prime": 45.0,
    "happywan": 45.0,
    "wan3.0-video": 15.0,
    "wan2.7-videoedit": 10.0,
    "happyhorse-1.0": 15.0,
}
DEFAULT_EDIT_MODEL = "happywan-prime"

_COMMON_ASPECTS = (
    ("16:9", 16 / 9),
    ("9:16", 9 / 16),
    ("1:1", 1.0),
    ("4:3", 4 / 3),
    ("3:4", 3 / 4),
    ("4:5", 4 / 5),
    ("21:9", 21 / 9),
)


def resolve_ffmpeg() -> str:
    """Find ffmpeg without assuming ffprobe exists next to it."""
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


def run_ffmpeg(ffmpeg: str, args: list, timeout: float = 300.0) -> str:
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        # A long reference decodes slower than the default budget; a bare
        # traceback would read as "the skill is broken" instead of "raise it".
        raise SystemExit(
            f"ffmpeg 分析超时（{timeout:g}s）：提高 --timeout，"
            "或先截一段更短的参考片再用 --file 传入",
        )
    except OSError as exc:
        raise SystemExit(f"ffmpeg 无法执行（{ffmpeg}）：{exc}")
    return result.stderr


def probe_container(ffmpeg: str, path: str) -> dict:
    stderr = run_ffmpeg(ffmpeg, ["-i", path], timeout=60)
    duration = 0.0
    match = _DURATION_RE.search(stderr)
    if match:
        duration = (
            int(match.group(1)) * 3600
            + int(match.group(2)) * 60
            + float(match.group(3))
        )
    width = height = 0
    size = _SIZE_RE.search(stderr)
    if size:
        width, height = int(size.group(1)), int(size.group(2))
    # Does the file carry any audio at all? A silent reference cannot have
    # a native soundtrack, so the agent must not claim one.
    audio = _AUDIO_RE.search(stderr)
    return {
        "durationSeconds": round(duration, 2),
        "width": width,
        "height": height,
        "hasAudio": bool(audio),
        "audioCodec": audio.group(1) if audio else "",
    }


def probe_silence(
    ffmpeg: str,
    path: str,
    duration: float = 0.0,
    timeout: float = 900.0,
) -> dict:
    """Rough speech/BGM activity: how much of the clip is near-silent.

    Not an ASR replacement — it only separates "has continuous audio" from
    "mostly silent with sparse hits", which is what tells a narration-driven
    cut apart from an ambient one.
    """
    stderr = run_ffmpeg(
        ffmpeg,
        [
            "-i",
            path,
            "-af",
            "silencedetect=noise=-35dB:d=0.6",
            "-f",
            "null",
            "-",
        ],
        timeout=timeout,
    )
    starts = [float(value) for value in _SILENCE_START_RE.findall(stderr)]
    ends = [float(value) for value in _SILENCE_END_RE.findall(stderr)]
    total = 0.0
    for index, start in enumerate(starts):
        # Older ffmpeg builds leave a run that reaches EOF unterminated;
        # without the duration fallback the trailing silence disappears.
        end = ends[index] if index < len(ends) else duration
        if end > start:
            total += end - start
    return {
        "silenceSegments": len(starts),
        "silenceSeconds": round(total, 2),
    }


def detect_cuts(
    ffmpeg: str,
    path: str,
    threshold: float,
    timeout: float,
) -> list:
    stderr = run_ffmpeg(
        ffmpeg,
        [
            "-i",
            path,
            "-vf",
            f"scale=320:-2,select='gt(scene,{threshold})',showinfo",
            "-an",
            "-f",
            "null",
            "-",
        ],
        timeout=timeout,
    )
    values = (float(match) for match in _CUT_PTS_RE.findall(stderr))
    return sorted(dict.fromkeys(round(value, 2) for value in values))


def shot_edges(
    cut_times: list,
    duration_seconds: float,
    min_shot_seconds: float = 0.2,
    merge_under: float = 0.4,
) -> list:
    if duration_seconds <= 0:
        return []
    edges = [0.0]
    for value in sorted(dict.fromkeys(float(cut) for cut in cut_times)):
        if value <= min_shot_seconds:
            continue
        if value >= duration_seconds - min_shot_seconds:
            continue
        if value - edges[-1] < merge_under:
            continue
        edges.append(round(value, 2))
    edges.append(round(duration_seconds, 2))
    return edges


def aspect_ratio_label(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return ""
    ratio = width / height
    for label, value in _COMMON_ASPECTS:
        if abs(ratio - value) / value < 0.03:
            return label
    divisor = math.gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def _best_phase(
    residuals: list,
    period: float,
    tolerance: float,
) -> tuple:
    """Best offset for one period: the music rarely starts on frame 0."""
    best_hits, best_offset = 0, 0.0
    for base in set(round(value, 2) for value in residuals):
        hits = 0
        for value in residuals:
            gap = abs(value - base)
            if min(gap, period - gap) <= tolerance:
                hits += 1
        if hits > best_hits:
            best_hits, best_offset = hits, base
    return best_hits, round(best_offset, 2)


def beat_grid(
    cuts: list,
    duration: float,
    tolerance: float = 0.12,
) -> dict:
    """Find the rhythmic grid the cut points snap to (montage detection).

    A beat-synced montage cuts on the music, so the cut times themselves
    spell the tempo. Two things matter and both were learned by testing a
    real montage: the grid has a *phase* (the first beat is not at 0.0s),
    and a very short grid collects matches by chance, so the search keeps
    the phase and discounts the random baseline.
    """
    points = [value for value in cuts if 0.1 < value < duration - 0.1]
    if len(points) < 6 or duration <= 0:
        return {"detected": False, "reason": "too few cuts"}
    best = None
    for step in range(15, 201):
        period = step / 100.0
        residuals = [point % period for point in points]
        hits, offset = _best_phase(residuals, period, tolerance)
        ratio = hits / len(points)
        # Random cuts land in a tolerance window with probability
        # 2*tolerance/period; only the excess over that is evidence.
        adjusted = ratio - (2.0 * tolerance / period)
        if best is None or adjusted > best[0] + 1e-9:
            best = (adjusted, period, hits, ratio, offset)
    if best is None:
        return {"detected": False, "reason": "no candidate period"}
    adjusted, period, hits, ratio, offset = best
    # The grid is often a fine sub-beat (half/quarter notes). Report the
    # perceptual beat as the smallest multiple that lands in a musical
    # range; a grid already inside that range stays as it is (multiplying a
    # 0.55s grid by two would report 54 BPM for a 109 BPM track).
    beat = period
    multiple = 1
    if not 0.4 <= period <= 1.2:
        for factor in (2, 3, 4, 6, 8):
            candidate = round(period * factor, 2)
            if 0.4 <= candidate <= 1.2:
                beat, multiple = candidate, factor
                break
    edges = [0.0, *sorted(points), duration]
    beats_per_shot: dict = {}
    for start, end in zip(edges, edges[1:]):
        length = end - start
        if length <= 0:
            continue
        key = str(max(1, round(length / beat)))
        beats_per_shot[key] = beats_per_shot.get(key, 0) + 1
    return {
        "detected": ratio >= 0.6 and adjusted >= 0.25,
        "gridSeconds": round(period, 2),
        "beatSeconds": round(beat, 2),
        "beatMultiple": multiple,
        "bpm": round(60.0 / beat, 1),
        "offsetSeconds": offset,
        "onBeatRatio": round(ratio, 2),
        "onGridCuts": hits,
        "cutCount": len(points),
        "toleranceSeconds": tolerance,
        "beatsPerShot": dict(
            sorted(beats_per_shot.items(), key=lambda row: int(row[0])),
        ),
        "montageScore": round(
            min(1.0, ratio) * (1.0 if beat <= 1.2 else 0.6),
            2,
        ),
    }


def derive_dials(shots: list) -> dict:
    """Taste dials measured from the cut, same thresholds as Creator."""
    lengths = [float(value) for value in shots if value > 0]
    if not lengths:
        return {}
    total = sum(lengths)
    avg = total / len(lengths)
    if avg < 2.0:
        energy = "high"
    elif avg < 4.5:
        energy = "mid"
    else:
        energy = "low"
    per_minute = len(lengths) / total * 60.0 if total > 0 else 0.0
    if 0 < per_minute <= 6.0:
        density = "low"
    elif per_minute <= 14.0:
        density = "mid"
    else:
        density = "high"
    return {
        "energy": energy,
        "density": density,
        "shotsPerMinute": round(per_minute, 2),
    }


def pacing_text(shots: list, duration_seconds: float) -> str:
    if not shots:
        return ""
    ordered = sorted(shots)
    median = (
        ordered[len(ordered) // 2]
        if len(ordered) % 2
        else (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
    )
    listed = ", ".join(f"{value:g}s" for value in shots[:8])
    more = "…" if len(shots) > 8 else ""
    return (
        f"参考片实测：{len(shots)} 镜 / {round(duration_seconds, 2):g}s，"
        f"平均 {round(sum(shots) / len(shots), 2):g}s，"
        f"中位 {round(median, 2):g}s；镜长序列 [{listed}]{more}"
    )


def find_windows(edges: list, max_seconds: float, limit: int = 3) -> list:
    """Every shot-aligned window that fits one edit call, best first.

    A window starting or ending mid-shot is what makes a replica feel cut
    off, so only real boundaries are candidates. Longer windows win (more
    story per call), earlier windows break ties (hooks live up front).
    """
    if len(edges) < 2:
        return []
    windows = []
    for start_index in range(len(edges) - 1):
        start = edges[start_index]
        if edges[-1] - start < 1.0:
            continue
        for end_index in range(len(edges) - 1, start_index, -1):
            end = edges[end_index]
            length = round(end - start, 2)
            if length > max_seconds:
                continue
            if length < 2.0:
                break
            shot_count = end_index - start_index
            # Prefer using the budget, and prefer windows with more than a
            # single shot: a one-shot window cannot show a cut rhythm.
            score = length
            if shot_count >= 2:
                score += 5
            score -= start / max(1.0, edges[-1]) * 3
            windows.append(
                {
                    "start": round(start, 2),
                    "end": round(end, 2),
                    "durationSeconds": length,
                    "shotCount": shot_count,
                    "score": round(score, 2),
                },
            )
            break
    windows.sort(key=lambda row: -row["score"])
    kept: list = []
    for row in windows:
        if any(_overlap(row, other) > 0.7 for other in kept):
            continue
        kept.append(row)
        if len(kept) >= limit:
            break
    return kept


def _overlap(left: dict, right: dict) -> float:
    start = max(left["start"], right["start"])
    end = min(left["end"], right["end"])
    shorter = min(
        left["end"] - left["start"],
        right["end"] - right["start"],
    )
    if shorter <= 0:
        return 0.0
    return max(0.0, end - start) / shorter


def window_shot_durations(
    cuts: list,
    window: dict,
    merge_under: float,
) -> list:
    """Shot lengths inside one window, offset to the clip's own timeline."""
    inner = [
        value - window["start"]
        for value in cuts
        if window["start"] < value < window["end"]
    ]
    edges = shot_edges(
        inner,
        window["durationSeconds"],
        merge_under=merge_under,
    )
    return [
        round(end - start, 2) for start, end in zip(edges, edges[1:])
    ]


def cut_window(
    ffmpeg: str,
    path: str,
    window: dict,
    target: str,
) -> str:
    """Re-encode: stream copy would start on the previous keyframe."""
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{window['start']}",
            "-t",
            f"{window['durationSeconds']}",
            "-i",
            path,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            target,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=900,
    )
    return target


def export_frames(
    ffmpeg: str,
    path: str,
    shots: list,
    out_dir: str,
    max_frames: int = 8,
) -> list:
    """One frame at the middle of each shot, for the agent to look at."""
    lengths = [float(value) for value in shots if value > 0]
    midpoints = []
    cursor = 0.0
    for length in lengths:
        midpoints.append(round(cursor + length / 2, 2))
        cursor += length
    if max_frames and len(midpoints) > max_frames:
        step = len(midpoints) / max_frames
        midpoints = [
            midpoints[int(index * step)] for index in range(max_frames)
        ]
    elif max_frames and cursor > 0 and len(midpoints) < max_frames:
        # One long take yields a single midpoint, which cannot show how the
        # light or the framing drifts. Top up with an even spread instead.
        spread = [
            round(cursor * (index + 0.5) / max_frames, 2)
            for index in range(max_frames)
        ]
        midpoints = sorted(set(midpoints) | set(spread))
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for index, stamp in enumerate(midpoints):
        target = os.path.join(out_dir, f"frame-{index:03d}.jpg")
        try:
            subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-ss",
                    f"{stamp}",
                    "-i",
                    path,
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=512:-2",
                    "-q:v",
                    "4",
                    target,
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=90,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if os.path.isfile(target) and os.path.getsize(target) > 0:
            written.append({"seconds": stamp, "path": target})
    return written


def bilibili_cookie() -> str:
    try:
        request = urllib.request.Request(
            "https://api.bilibili.com/x/frontend/finger/spi",
            headers={
                "User-Agent": USER_AGENT,
                "Referer": "https://www.bilibili.com/",
            },
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read()).get("data") or {}
    except (urllib.error.URLError, OSError, ValueError):
        return ""
    return "; ".join(
        part
        for part in (
            f"buvid3={data['b_3']}" if data.get("b_3") else "",
            f"buvid4={data['b_4']}" if data.get("b_4") else "",
        )
        if part
    )


def bilibili_direct_url(bvid: str, quality: int) -> dict:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://www.bilibili.com/",
    }
    cookie = bilibili_cookie()
    if cookie:
        headers["Cookie"] = cookie

    def fetch(url):
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=25) as response:
            return json.loads(response.read())

    view = fetch(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
    if view.get("code") != 0:
        raise SystemExit(f"Bilibili view 失败: {view.get('code')}")
    data = view["data"]
    play = fetch(
        "https://api.bilibili.com/x/player/playurl"
        f"?bvid={bvid}&cid={data['cid']}&qn={quality}&fnval=1&platform=html5",
    )
    streams = (play.get("data") or {}).get("durl") or []
    if not streams or not streams[0].get("url"):
        raise SystemExit(
            "Bilibili playurl 没有返回可下载直链，请自行下载后用 --file 传入",
        )
    return {
        "directUrl": streams[0]["url"],
        "sourceUrl": f"https://www.bilibili.com/video/{bvid}",
        "sourceTitle": data.get("title") or bvid,
        "sourceAuthor": (data.get("owner") or {}).get("name") or "",
        "sourceCategory": data.get("tname") or "",
        "sourcePlatform": "bilibili",
    }


def referer_for(url: str) -> str:
    """CDNs check the Referer: Bilibili rejects Douyin's and vice versa."""
    host = urllib.parse.urlparse(url).netloc.lower()
    if any(word in host for word in ("douyin", "zjcdn", "douyinvod")):
        return "https://www.douyin.com/"
    if any(word in host for word in ("bilibili", "bilivideo", "hdslb")):
        return "https://www.bilibili.com/"
    return ""


def platform_for(url: str) -> str:
    host = urllib.parse.urlparse(url).netloc.lower()
    if any(word in host for word in ("douyin", "zjcdn", "douyinvod")):
        return "douyin"
    if any(word in host for word in ("bilibili", "bilivideo", "hdslb")):
        return "bilibili"
    return host


def _copy_stream(url: str, target: str, headers: dict, context=None) -> int:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(
        request,
        timeout=600,
        context=context,
    ) as response, open(target, "wb") as handle:
        written = 0
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            written += len(chunk)
            handle.write(chunk)
        # A CDN error page is a "successful" 200 with a tiny body; without
        # this check the pipeline quietly measures a 0-second video.
        if os.path.getsize(target) < 10 * 1024:
            raise ValueError(
                f"body too small: {os.path.getsize(target)} bytes",
            )
        return written


def download(url: str, target: str) -> int:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Range": "bytes=0-",
    }
    referer = referer_for(url)
    if referer:
        headers["Referer"] = referer
    try:
        return _copy_stream(url, target, headers)
    except urllib.error.HTTPError as exc:
        # A signed CDN link expires within minutes; say so instead of
        # letting a bare traceback reach the agent.
        raise SystemExit(
            f"直链下载失败 HTTP {exc.code}（{urllib.parse.urlparse(url).netloc}）——"
            "签名链接通常几分钟内过期：回到页面重新取一次 currentSrc，"
            "或改用 --file 传入已下载文件",
        )
    except ValueError as exc:
        raise SystemExit(
            f"下载内容异常（{exc}）：拿到的大概是 CDN 错误页。"
            "重试一次，或改用 --file 传入本地文件",
        )
    except urllib.error.URLError as exc:
        if "CERTIFICATE_VERIFY_FAILED" not in str(exc):
            raise SystemExit(f"直链下载失败：{exc}")
        # Some CDN edges serve a chain this OpenSSL build refuses to verify
        # (missing keyUsage on an intermediate). The bytes are decoded by
        # ffmpeg immediately after, so a bad body still fails fast.
        print(
            "警告：CDN 证书校验失败，已改为不校验证书重试一次（仅媒体直链）",
            file=sys.stderr,
        )
        try:
            return _copy_stream(
                url,
                target,
                headers,
                context=ssl._create_unverified_context(),
            )
        except (urllib.error.URLError, OSError) as retry_exc:
            raise SystemExit(f"直链下载失败（已重试一次）：{retry_exc}")
    except OSError as exc:
        raise SystemExit(f"直链下载失败：{exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="measure and cut a reference")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", help="already downloaded reference video")
    source.add_argument("--bvid", help="Bilibili BV id or page URL")
    source.add_argument("--url", help="directly downloadable media URL")
    parser.add_argument("--work", required=True, help="working directory")
    parser.add_argument("--quality", type=int, default=32, help="Bilibili qn")
    parser.add_argument("--threshold", type=float, default=0.1)
    parser.add_argument("--merge-under", type=float, default=0.4)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--edit-model", default=DEFAULT_EDIT_MODEL)
    parser.add_argument(
        "--max-window",
        type=float,
        default=0.0,
        help="0 = derive from --edit-model",
    )
    parser.add_argument("--windows", type=int, default=3)
    parser.add_argument("--frames", type=int, default=8)
    parser.add_argument(
        "--audio-probe",
        action="store_true",
        help="measure near-silent spans to tell narration from ambience",
    )
    args = parser.parse_args()

    ffmpeg = resolve_ffmpeg()
    if not ffmpeg:
        raise SystemExit(
            "找不到 ffmpeg；请安装后设置 CREATOR_FFMPEG_PATH，"
            "或把 ffmpeg 放进 PATH",
        )
    max_window = float(args.max_window) or EDIT_MODEL_MAX_SECONDS.get(
        args.edit_model,
        15.0,
    )
    work = os.path.abspath(args.work)
    os.makedirs(work, exist_ok=True)
    clips_dir = os.path.join(work, "clips")
    # Kept apart from sample_frames.py's ``frames/``: a mixed directory
    # makes the agent open shot thumbnails thinking they are the timeline.
    frames_dir = os.path.join(work, "shots")
    os.makedirs(clips_dir, exist_ok=True)

    meta = {
        "sourceUrl": "",
        "sourcePlatform": "",
        "sourceTitle": "",
        "sourceAuthor": "",
        "sourceCategory": "",
    }
    path = ""
    if args.file:
        path = os.path.abspath(args.file)
        meta["sourcePlatform"] = "local"
    elif args.bvid:
        match = _BVID_RE.fullmatch(args.bvid) or _BVID_RE.search(args.bvid)
        if not match:
            raise SystemExit(f"无法从 {args.bvid!r} 解析出 BV 号")
        info = bilibili_direct_url(match.group(0), args.quality)
        path = os.path.join(work, f"{match.group(0)}.mp4")
        download(info["directUrl"], path)
        meta.update(info)
    elif args.url:
        path = os.path.join(work, "reference.mp4")
        download(args.url, path)
        meta["sourceUrl"] = args.url
        meta["sourcePlatform"] = platform_for(args.url)
    if not path or not os.path.isfile(path):
        raise SystemExit(f"参考视频不可读: {path}")

    container = probe_container(ffmpeg, path)
    if container["durationSeconds"] <= 0:
        raise SystemExit(
            "探测不到时长：参考视频可能不完整或不是视频文件。"
            "重试下载，或改用 --file 传入本地文件",
        )
    cuts = detect_cuts(ffmpeg, path, args.threshold, args.timeout)
    merge_used = args.merge_under
    edges = shot_edges(
        cuts,
        container["durationSeconds"],
        merge_under=merge_used,
    )
    shots = [
        round(end - start, 2) for start, end in zip(edges, edges[1:])
    ]
    # AI-generated footage turns camera motion into "cuts" that are not
    # cuts: at 0.4s merge distance a 2-minute clip reads as 200+ shots, and
    # no storyboard can be written from that. One automatic retry at the
    # coarser distance keeps the reading task honest.
    merge_adjusted = False
    if shots and merge_used < 0.7 and sum(shots) / len(shots) < 0.8:
        merge_used = 0.7
        edges = shot_edges(
            cuts,
            container["durationSeconds"],
            merge_under=merge_used,
        )
        shots = [
            round(end - start, 2) for start, end in zip(edges, edges[1:])
        ]
        merge_adjusted = True
    windows = find_windows(edges, max_window, args.windows)
    # A single continuous take (ambient beauty cut, one long monologue) has
    # no interior boundary, so no window fits the budget. That is a valid
    # reference, not a failure: the whole film is the content segment.
    windows_note = ""
    if not windows:
        windows_note = (
            f"没有可切的窗口（{len(shots)} 镜 / "
            f"{container['durationSeconds']:g}s，上限 {max_window:g}s）："
            "整片就是一个连续镜头或没有落在预算内的边界，"
            "直接用全片做内容复刻（需要分段时调大 --max-window）"
        )
    for index, window in enumerate(windows):
        window["shotDurationsSeconds"] = window_shot_durations(
            cuts,
            window,
            merge_used,
        )
        target = os.path.join(clips_dir, f"window-{index}.mp4")
        try:
            cut_window(ffmpeg, path, window, target)
            window["clipPath"] = target
        except (OSError, subprocess.SubprocessError) as exc:
            window["clipPath"] = ""
            window["clipError"] = f"{type(exc).__name__}"

    payload = {
        "ok": bool(shots),
        "workDir": work,
        "mediaPath": path,
        "durationSeconds": container["durationSeconds"],
        "width": container["width"],
        "height": container["height"],
        "aspectRatio": aspect_ratio_label(
            container["width"],
            container["height"],
        ),
        "hasAudio": container["hasAudio"],
        "audioCodec": container["audioCodec"],
        "audio": (
            {
                "hasAudio": container["hasAudio"],
                "codec": container["audioCodec"],
                **(
                    probe_silence(
                        ffmpeg,
                        path,
                        container["durationSeconds"],
                    )
                    if args.audio_probe and container["hasAudio"]
                    else {}
                ),
            }
        ),
        "rawCutCount": len(cuts),
        "sceneThreshold": args.threshold,
        "mergeUnder": merge_used,
        "mergeAdjusted": merge_adjusted,
        "shotCount": len(shots),
        "shotDurationsSeconds": shots,
        "avgShotSeconds": (
            round(sum(shots) / len(shots), 2) if shots else 0.0
        ),
        "pacing": pacing_text(shots, container["durationSeconds"]),
        "editModel": args.edit_model,
        "maxWindowSeconds": max_window,
        "windows": windows,
        "windowsNote": windows_note,
        "recommendedWindow": (
            next((row for row in windows if row.get("clipPath")), None)
        ),
        "beatGrid": beat_grid(cuts, container["durationSeconds"]),
        **derive_dials(shots),
        **meta,
    }

    best = payload["recommendedWindow"]
    if args.frames:
        # Without a usable window the frames still have to exist: reading
        # the picture is the whole point of the next stage, and a single
        # take is exactly the case where the agent has nothing else to look at.
        source_path = best["clipPath"] if best else path
        clip_shots = (
            list(best.get("shotDurationsSeconds") or shots) if best else shots
        )
        payload["frames"] = export_frames(
            ffmpeg,
            source_path,
            clip_shots,
            frames_dir,
            args.frames,
        )
        payload["frameCount"] = len(payload["frames"])
        payload["framesSource"] = "window" if best else "full"

    target = os.path.join(work, "analyze.json")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(target, "w", encoding="utf-8") as handle:
        handle.write(text)
    payload["reportPath"] = target
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
