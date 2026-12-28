# -*- coding: utf-8 -*-
"""Run the creator-template-factory skill scripts as one guarded tool.

The skill (SKILL.md + four measurement/render scripts) is imported at runtime
into the data root's managed skills dir rather than vendored in the plugin;
``skill_dir`` resolves the imported copy, falling back to a bundled one. The
Creator main agent has no shell, so this module is the only bridge between
the model and those scripts. Every argument is whitelisted per action, the
subprocess runs with the skill directory as cwd, and stdout is parsed as JSON
when possible so the agent gets structured data instead of a wall of text.

The YOLO gate lives here: under ``media_review.mode=auto_approve`` nobody
would confirm the candidate pick, the form or the slots, so ``search`` and
any network-fed ``measure`` (``url``/``bvid``) are refused before touching
the network; measuring a local ``file`` stays allowed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Mapping

from models.config import (
    MEDIA_REVIEW_AUTO_APPROVE,
    get_media_review_mode,
    load_skills_config,
)

SKILL_NAME = "creator-template-factory"
_BUNDLED_SKILL_DIR = (
    Path(__file__).resolve().parents[1] / "skills" / SKILL_NAME
)

SKILL_STATUS_OK = "ok"
SKILL_STATUS_DISABLED = "disabled"
SKILL_STATUS_MISSING = "missing"
SKILL_STATUS_OUTSIDE = "outside"

_SKILL_STATUS_ERRORS = {
    SKILL_STATUS_DISABLED: (f"技能 {SKILL_NAME} 已禁用：请在 Creator 技能面板启用后重试"),
    SKILL_STATUS_MISSING: (
        f"未找到 {SKILL_NAME} 技能：请在技能面板导入该技能" "（zip 需包含 scripts/ 目录）后重试"
    ),
    SKILL_STATUS_OUTSIDE: (
        f"技能 {SKILL_NAME} 的配置路径不在 Creator 托管技能目录内；"
        "出于安全，本工具只执行托管目录里的脚本。请在技能面板重新安装"
    ),
}


def resolve_skill() -> tuple[str, Path | None]:
    """Resolve the skill root and report why it is unusable.

    Only directories under the managed skills root are executable: a
    hand-edited ``skills_config`` entry may point anywhere on disk, and this
    tool runs whatever it finds there without further confirmation.
    """
    from services.media_files.user_skills import managed_skills_root

    try:
        root = managed_skills_root().resolve()
        for entry in load_skills_config():
            if entry.name != SKILL_NAME:
                continue
            if not entry.enabled:
                return SKILL_STATUS_DISABLED, None
            candidate = Path(entry.path).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                return SKILL_STATUS_OUTSIDE, None
            if (candidate / "scripts").is_dir():
                return SKILL_STATUS_OK, candidate
            return SKILL_STATUS_MISSING, None
    except Exception:  # noqa: BLE001
        pass
    if (_BUNDLED_SKILL_DIR / "scripts").is_dir():
        return SKILL_STATUS_OK, _BUNDLED_SKILL_DIR
    return SKILL_STATUS_MISSING, None


def skill_dir() -> Path | None:
    """Backwards-compatible accessor: the usable skill root or None."""
    status, path = resolve_skill()
    return path if status == SKILL_STATUS_OK else None


SCRIPTS = {
    "search": "hot_search.py",
    "measure": "analyze_reference.py",
    "sample": "sample_frames.py",
    "compose": "compose_content_prompt.py",
}

TIMEOUT_SECONDS = {
    "search": 120.0,
    "measure": 900.0,
    "sample": 300.0,
    "compose": 60.0,
}

YOLO_REFUSAL = (
    "hot_clone_run 已禁用：Creator 处于无人值守模式"
    "（media_review.mode = auto_approve）。该模式下选片、定形态、填槽、"
    "提交生成、生成后审查、自动续跑全程无人确认，会产出用户不想要的成片"
    "还接着跑。请先在 Creator 设置里把「生成媒体审查」改回 required 再重试。"
)

MEASURE_NETWORK_REFUSAL = (
    "hot_clone_run 已禁用联网测量：Creator 处于无人值守模式"
    "（media_review.mode = auto_approve），带 url/bvid 的 measure 会自行"
    "下载外部视频且后续无人确认。请改回 required，或改用本地 file 参数。"
)

_ARG_FLAGS = {
    "query": "--query",
    "platform": "--platform",
    "keyword": "--keyword",
    "limit": "--limit",
    "shortlist": "--shortlist",
    "minViews": "--min-views",
    "maxDuration": "--max-duration",
    "url": "--url",
    "bvid": "--bvid",
    "file": "--file",
    "work": "--work",
    "editModel": "--edit-model",
    "maxWindow": "--max-window",
    "threshold": "--threshold",
    "mergeUnder": "--merge-under",
    "audioProbe": "--audio-probe",
    "fromAnalyze": "--from-analyze",
    "video": "--video",
    "out": "--out",
    "interval": "--interval",
    "grid": "--grid",
    "width": "--width",
    "startEnd": "--start-end",
    "fromJson": "--from-json",
    "analyze": "--analyze",
    "briefOut": "--brief-out",
    "templateOut": "--template-out",
    "noTemplate": "--no-template",
    "templateId": "--id",
    "printOnly": "--print-only",
    "noAuto": "--no-auto",
}

_ALLOWED = {
    "search": {
        "query",
        "platform",
        "keyword",
        "limit",
        "shortlist",
        "minViews",
        "maxDuration",
        "noAuto",
    },
    "measure": {
        "url",
        "bvid",
        "file",
        "work",
        "editModel",
        "maxWindow",
        "threshold",
        "mergeUnder",
        "audioProbe",
    },
    "sample": {
        "fromAnalyze",
        "video",
        "out",
        "interval",
        "grid",
        "width",
        "startEnd",
    },
    "compose": {
        "fromJson",
        "analyze",
        "out",
        "briefOut",
        "templateOut",
        "noTemplate",
        "templateId",
        "printOnly",
    },
}

_BOOL_FLAGS = {"audioProbe", "noTemplate", "printOnly", "noAuto"}


def default_work_dir() -> Path:
    """One scratch tree per run, under the Creator data root.

    Mirrors the compose script's default root instead of
    ``require_creator_data_root``: the tool also runs outside a booted
    runtime (CLI probes, tests), where the env var is unset.
    """
    root = os.environ.get("CREATOR_DATA_ROOT", "").strip()
    base = Path(root) if root else Path.home() / ".qwenpaw" / "creator-runtime"
    return base / "hot-clone" / uuid.uuid4().hex[:12]


def _default_paths(action: str, params: dict) -> dict:
    """Fill the output paths the agent usually forgets."""
    if action == "measure" and not params.get("work"):
        params["work"] = str(default_work_dir())
    if action == "sample" and not params.get("out"):
        anchor = params.get("fromAnalyze") or params.get("video") or ""
        if anchor:
            params["out"] = str(Path(anchor).parent / "frames")
    if action == "compose":
        anchor = Path(params.get("fromJson") or "")
        if anchor and not params.get("out"):
            params["out"] = str(anchor.parent / "content-prompt.md")
        if anchor and not params.get("briefOut"):
            params["briefOut"] = str(anchor.parent / "format-brief.md")
    return params


def build_argv(
    action: str,
    params: Mapping[str, Any],
    root: Path,
) -> list[str]:
    allowed = _ALLOWED[action]
    script = root / "scripts" / SCRIPTS[action]
    argv = [sys.executable, str(script)]
    for key, value in dict(params).items():
        if key == "action" or value in (None, ""):
            continue
        if key not in allowed:
            raise ValueError(f"action={action} 不接受参数 {key!r}")
        flag = _ARG_FLAGS[key]
        if key in _BOOL_FLAGS:
            if value:
                argv.append(flag)
            continue
        argv.extend([flag, str(value)])
    return argv


def run_hot_clone(action: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """Execute one whitelisted script invocation and return its payload."""
    if action not in SCRIPTS:
        return {
            "ok": False,
            "error": f"未知 action: {action!r}（可选 search/measure/sample/compose）",
        }
    if (
        action == "search"
        and get_media_review_mode() == MEDIA_REVIEW_AUTO_APPROVE
    ):
        return {"ok": False, "error": YOLO_REFUSAL, "gated": "yolo"}
    if (
        action == "measure"
        and (params.get("url") or params.get("bvid"))
        and get_media_review_mode() == MEDIA_REVIEW_AUTO_APPROVE
    ):
        return {
            "ok": False,
            "error": MEASURE_NETWORK_REFUSAL,
            "gated": "yolo",
        }
    status, root = resolve_skill()
    if status != SKILL_STATUS_OK:
        return {
            "ok": False,
            "error": _SKILL_STATUS_ERRORS[status],
            "skill": status,
        }
    # projectId is consumed by the tool layer (frame ingest), never by the
    # CLI; leaving it in params would trip the per-action whitelist.
    mutable = _default_paths(
        action,
        {
            key: value
            for key, value in dict(params).items()
            if key != "projectId"
        },
    )
    try:
        argv = build_argv(action, mutable, root)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        proc = subprocess.run(
            argv,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS[action],
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error": (
                f"{action} 超时（{TIMEOUT_SECONDS[action]:g}s）："
                "参考片过长或解码过慢，缩短区间后重试"
            ),
        }
    stdout = proc.stdout.strip()
    payload: Any = stdout
    if stdout:
        try:
            payload = json.loads(stdout)
        except ValueError:
            pass
    return {
        "ok": proc.returncode == 0,
        "action": action,
        "exitCode": proc.returncode,
        "workDir": mutable.get("work", ""),
        "result": payload,
        "stderr": proc.stderr.strip()[-2000:],
    }


__all__ = [
    "MEASURE_NETWORK_REFUSAL",
    "SKILL_NAME",
    "SKILL_STATUS_DISABLED",
    "SKILL_STATUS_MISSING",
    "SKILL_STATUS_OK",
    "SKILL_STATUS_OUTSIDE",
    "YOLO_REFUSAL",
    "build_argv",
    "default_work_dir",
    "resolve_skill",
    "run_hot_clone",
    "skill_dir",
]
