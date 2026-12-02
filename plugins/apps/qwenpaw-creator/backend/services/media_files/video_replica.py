# -*- coding: utf-8 -*-
"""Replica orchestration: re-create a reference video into a project timeline.

Two modes (see ``user_templates.ReplicaRecipe``):

- ``subject_swap``: cut the reference into <=10s segments, edit each with the
  subject reference (wan3.0 All-in-One edit), remux the ORIGINAL audio back per
  segment, then import each produced segment as a source asset and place it on
  the timeline as an ``EditCreation`` (original_sound preserve) element. The
  existing compose concatenates while keeping the original song.
- ``narrative_rewrite``: keep character identity via the subject reference and
  drive a NEW plot with reference-to-video; produced segments keep their own
  (regenerated) audio. No remux.

Only produced segments enter the project; the raw reference is temporary and
cleaned up. Reuses Creator config (endpoint/key), the OSS temporary upload and
the sanctioned store/commit mutation path.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx

from models import config as model_config
from models.concurrency import model_slot
from models.media_transport import upload_file_to_oss
from models.video_capabilities import video_edit_max_input_seconds
from domain.enums import CreatorGoalStatus
from domain.errors import ValidationError
from services.file_agent_runtime.models import (
    AgentRunStatus,
    CreatorAgentRunRecord,
)
from services.file_agent_runtime.run_store import CreatorAgentRunStore
from services.runtime_files.session_store import SessionStateConflict
from services.project_files.assets import AssetFileStore
from services.project_files.models import Project
from services.runtime_files.models import (
    ChangeOrigin,
    CreatorSessionStatus,
    ReviewPolicy,
)
from utils.logger import setup_logger

logger = setup_logger("services.media_files.video_replica")

_OSS_POLICY_URL = "https://dashscope.aliyuncs.com/api/v1/uploads"
_RUNNING: dict[str, asyncio.Task] = {}
ADHOC_TEMPLATE_ID = "adhoc:replica"


def replica_template_for(snap):
    """Saved template recipe, or a synthesized one for template-free runs."""
    from services.media_files.user_templates import (
        ReplicaRecipe,
        UserVideoTemplate,
        load_user_template,
    )

    settings = snap.project.settings
    if settings.replica_template_id:
        template = load_user_template(settings.replica_template_id)
        if template is not None and template.replica is not None:
            return template
    if settings.replica_adhoc:
        return UserVideoTemplate(
            template_id=ADHOC_TEMPLATE_ID,
            name="无模板复刻",
            replica=ReplicaRecipe(
                edit_model=(
                    model_config.get_video_model_name() or "wan3.0-video"
                ),
            ),
        )
    return None


_CAP_RE = re.compile(r"前\s*(\d+(?:\.\d+)?|[一二两三四五六七八九十半]+)\s*(分钟|分种|秒|min|s|m)")
_ZH_DIGITS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _zh_num(text: str) -> float | None:
    if text.replace(".", "", 1).isdigit():
        return float(text)
    if text == "半":
        return 0.5
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _ZH_DIGITS.get(left, 1) if left else 1
        ones = _ZH_DIGITS.get(right, 0) if right else 0
        return float(tens * 10 + ones)
    return float(_ZH_DIGITS[text]) if text in _ZH_DIGITS else None


def replica_running(
    services,
    project_id: str,
    ignore_run_id: str | None = None,
) -> bool:
    """True when a replica run owns the project (registry or durable lease).

    ``ignore_run_id`` skips the caller's own live run: the Agent invokes the
    orchestration tool from inside its own RUNNING run, which must not be
    mistaken for an in-flight replica.
    """
    task = _RUNNING.get(project_id)
    if task is not None and not task.done():
        return True
    try:
        session = services.sessions.get_project_session_snapshot(project_id)
        if session.active_run_id and session.active_run_id != ignore_run_id:
            run = CreatorAgentRunStore(services.root).get(
                project_id, session.active_run_id,
            )
            return run.status is AgentRunStatus.RUNNING
    except Exception:  # noqa: BLE001
        return False
    return False


async def start_adhoc_replica(
    services,
    project_id: str,
    prompt: str = "",
    resume: bool = False,
    interrupt_agent: bool = True,
    ignore_run_id: str | None = None,
) -> dict:
    """Template-free replica trigger shared by the HTTP endpoint and the Agent.

    The Agent tool path passes ``interrupt_agent=False``: it must never abort
    its own turn. The adhoc stamp already makes later turns skip the Agent
    coordinator, and the background run owns production from here on.
    ``ignore_run_id`` keeps the caller's own live run out of the running
    guard (see ``replica_running``).
    """
    if replica_running(services, project_id, ignore_run_id=ignore_run_id):
        return {"projectId": project_id, "alreadyRunning": True}
    snapshot = await asyncio.to_thread(services.projects.read, project_id)
    text = (prompt or snapshot.project.description or "").strip()
    if not text:
        raise ValidationError("请填写复刻目标描述（prompt）。")
    candidate = snapshot.project.model_dump(mode="json")
    candidate["settings"]["replica_adhoc"] = True
    candidate["settings"]["replica_template_id"] = None
    if not resume:
        candidate["timelines"]["items"]["timeline:main"]["elements_by_id"] = {}
    await services.commit_candidate(
        base=snapshot,
        candidate=candidate,
        origin="runtime_task",
        review_policy="auto_fix",
    )
    if interrupt_agent:
        # Deferred import: registry imports the driver, which imports this
        # module lazily — a top-level import would close the cycle.
        from services.file_agent_runtime.registry import (
            interrupt_creator_agent_runtime,
        )

        await interrupt_creator_agent_runtime(project_id)
    refreshed = await asyncio.to_thread(services.projects.read, project_id)
    template = replica_template_for(refreshed)
    if template is None or template.replica is None:
        raise ValidationError("无法合成复刻配方。")
    if resume:
        asyncio.create_task(resume_replica(services, project_id, text))
    else:
        async def _background() -> None:
            try:
                await run_replica(
                    services, template, prompt=text, project_id=project_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "replica background failed | project=%s | %s",
                    project_id, exc,
                )

        asyncio.create_task(_background())
    return {"projectId": project_id, "started": True, "resume": resume}


async def resume_replica(services, project_id: str, intent: str) -> None:
    """Restart a stopped replica for the segments missing from the timeline.

    A user message after a stop is a resume instruction, not a dead end: the
    run boundary re-activates the session and only missing segments generate.
    """
    snap = services.projects.read(project_id)
    template = replica_template_for(snap)
    if template is None or template.replica is None:
        return
    elements = snap.project.timelines.items["timeline:main"].elements_by_id
    present = {
        int(key.split("-")[1]) for key in elements
        if key.startswith("replica-")
    }
    subjects_up, source_up = await _uploaded_media(
        services, project_id, wait_seconds=1.0,
        exclude_image_versions=(
            {snap.project.settings.replica_background}
            if snap.project.settings.replica_background else set()
        ),
    )
    source = source_up if source_up is not None else template.replica.source_url
    work = Path(tempfile.mkdtemp(prefix="replica-resume-"))
    try:
        src = await asyncio.to_thread(_read_source, source, work)
        total = await asyncio.to_thread(_probe_duration, src)
        cap = (await _extract_intent([intent, snap.project.description]))[
            "cap_seconds"
        ]
        if cap is not None:
            total = min(total, cap)
        model_max = video_edit_max_input_seconds(template.replica.edit_model)
        seg_seconds = (
            model_max
            if template.replica.segment_seconds <= 0
            else min(template.replica.segment_seconds, model_max)
        )
        count = int((total - 0.05) // seg_seconds) + 1 if total > 0.05 else 0
        missing = {i for i in range(count) if i not in present}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not missing:
        _say(services, project_id, "复刻段已全部在时间线，无需重跑。")
        return
    await run_replica(
        services, template,
        prompt=intent or snap.project.description,
        project_id=project_id,
        subjects_bytes=subjects_up or None,
        source_bytes=source_up,
        skip_indices=present,
        cap_seconds=cap,
    )


def cancel_replica(project_id: str) -> bool:
    """Stop a project's replica run (the UI stop button path)."""
    cancelled = False
    task = _RUNNING.get(project_id)
    if task is not None and not task.done():
        task.cancel()
        cancelled = True
    # Runs orphaned by a hot reload are not in the registry; reach them by
    # coroutine frame so the stop button still works after a reload.
    for live in asyncio.all_tasks():
        coro = live.get_coro()
        if not getattr(coro, "__qualname__", "").endswith(
            ("run_replica", "_replica_background")
        ):
            continue
        frame = getattr(coro, "cr_frame", None)
        if frame is not None and frame.f_locals.get("project_id") == project_id:
            live.cancel()
            cancelled = True
    return cancelled


def _say(services, project_id: str, text: str) -> None:
    """Answer in the project chat so replica runs are not silent waits."""
    try:
        snap = services.sessions.get_project_session_snapshot(project_id)
        convs = services.sessions.list_conversations(project_id, snap.session_id)
        appended = services.sessions.append_message(
            project_id, snap.session_id, convs[0].conversation_id,
            role="assistant",
            content_parts=[{"type": "text", "text": text}],
            source="replica",
        )
        # The dock only catches up on message events; without one the bubble
        # and the session snapshot never refresh in the UI.
        services.sessions.append_event(
            project_id, snap.session_id,
            event_type="message.completed",
            actor="replica",
            message_id=appended.message.message_id,
            payload={
                "messageId": appended.message.message_id,
                "messageSeq": appended.message.message_seq,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica say failed | project=%s | %s", project_id, exc)


def _collect_instructions(services, project_id: str, state: dict) -> list[str]:
    """Consume pending user chat messages as replica instructions."""
    try:
        snap = services.sessions.get_project_session_snapshot(project_id)
        msgs = services.sessions.list_messages(
            project_id, snap.session_id, after_seq=state["seq"], limit=None,
        )
    except Exception:  # noqa: BLE001
        return []
    texts = [
        "".join(
            p.text for p in m.content_parts if getattr(p, "text", None)
        )
        for m in msgs if m.role == "user"
    ]
    if msgs:
        state["seq"] = max(m.message_seq for m in msgs)
        try:
            services.sessions.mark_messages_consumed(
                project_id, snap.session_id, through_seq=state["seq"],
            )
        except Exception:  # noqa: BLE001
            pass
    return texts


def _parse_cap(texts: list[str]) -> float | None:
    caps = []
    for text in texts:
        match = _CAP_RE.search(text)
        if match:
            value = _zh_num(match.group(1))
            if not value:
                continue
            caps.append(
                value * 60 if match.group(2) in ("分钟", "分种", "min", "m") else value
            )
    return min(caps) if caps else None


_INTENT_SYSTEM_PROMPT = (
    "你是视频复刻任务的意图解析器。从用户指令中提取源片时长上限，"
    '只输出 JSON：{"cap_seconds": number|null}。'
    "cap_seconds 为用户希望复刻的源片前缀时长（秒）："
    "“前1分钟”=60、“前一分钟”=60、“前半分钟”=30、“前30秒”=30、“前一分半”=90。"
    "容忍错别字与口语（如“分种”=分钟）。未提及时长则为 null。"
    "不要输出 JSON 以外的任何内容。"
)


async def _extract_intent(texts: list[str]) -> dict:
    """Let the configured Creator text model judge the duration intent.

    Regex (_parse_cap) is only the offline/keyless fallback; natural phrasing
    and typos are the LLM's job, not a pattern's.
    """
    joined = "；".join(t for t in texts if t and t.strip())
    if not joined:
        return {"cap_seconds": None, "source": "none"}
    try:
        from models import text_model

        raw = await text_model.chat_completion(
            joined,
            system_prompt=_INTENT_SYSTEM_PROMPT,
            temperature=0.0,
            timeout=60,
        )
        data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
        cap = data.get("cap_seconds")
        resolved = (
            float(cap) if isinstance(cap, (int, float)) and cap > 0 else None
        )
        logger.info("replica intent parsed by llm | cap=%s", resolved)
        return {"cap_seconds": resolved, "source": "llm"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica intent llm failed, regex fallback | %s", exc)
        return {"cap_seconds": _parse_cap(texts), "source": "regex"}


class _ReplicaRunBoundary:
    """Mirror the driver's run lifecycle so the Creator session state machine
    owns replica runs: UI working/stopped/idle stays truthful and stop/resume
    go through the same durable run/goal records as Agent runs."""

    def __init__(self, services, project_id: str):
        self.services = services
        self.project_id = project_id
        self.runs = CreatorAgentRunStore(services.root)
        self.session_id: str | None = None
        self.run_id: str | None = None
        self.goal_id: str | None = None

    async def start(self) -> None:
        try:
            await asyncio.to_thread(self._start)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "replica run boundary start failed | project=%s | %s",
                self.project_id, exc,
            )
            self.run_id = None

    def _start(self) -> None:
        snap = self.services.projects.read(self.project_id)
        session = self.services.sessions.get_project_session_snapshot(
            self.project_id,
        )
        msgs = self.services.sessions.list_messages(
            self.project_id, session.session_id, after_seq=0, limit=None,
        )
        user_msgs = [m for m in msgs if m.role == "user"]
        if not user_msgs:
            return
        message = user_msgs[-1]
        self.session_id = session.session_id
        self.goal_id = session.active_goal_id
        if self.goal_id is None:
            goal = self.services.sessions.create_goal(
                self.project_id, session.session_id, message.conversation_id,
                root_message_seq=message.message_seq,
                intent="".join(
                    p.text for p in message.content_parts
                    if getattr(p, "text", None)
                ) or "replica",
                metadata={"source": "replica"},
            )
            self.goal_id = goal.goal_id
        self.run_id = f"replica-run-{uuid.uuid4().hex[:24]}"
        self.runs.create(CreatorAgentRunRecord(
            run_id=self.run_id,
            project_id=self.project_id,
            session_id=session.session_id,
            goal_id=self.goal_id,
            conversation_id=message.conversation_id,
            round_id=f"replica-round-{self.run_id}",
            caused_by_message_id=message.message_id,
            caused_by_message_seq=message.message_seq,
            origin=ChangeOrigin.RUNTIME_TASK,
            review_policy=ReviewPolicy.AUTO_FIX,
            input_generation=snap.generation,
            input_etag=snap.etag,
        ))
        self.services.sessions.activate_run(
            self.project_id, session.session_id,
            goal_id=self.goal_id, run_id=self.run_id,
            status=CreatorSessionStatus.RUNNING,
        )
        self.services.sessions.set_goal_status(
            self.project_id, self.goal_id, CreatorGoalStatus.ACTIVE,
        )
        self.runs.transition(
            self.project_id, self.run_id,
            expected_status=AgentRunStatus.QUEUED,
            status=AgentRunStatus.RUNNING,
        )
        self.services.sessions.append_event(
            self.project_id, session.session_id,
            event_type="agent.run.started", actor="replica",
            payload={"runId": self.run_id, "goalId": self.goal_id},
        )

    async def finish(self, status: AgentRunStatus) -> None:
        if self.run_id is None:
            return
        try:
            await asyncio.to_thread(self._finish, status)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "replica run boundary finish failed | project=%s | %s",
                self.project_id, exc,
            )

    def _finish(self, status: AgentRunStatus) -> None:
        self.runs.transition(
            self.project_id, self.run_id,
            expected_status=AgentRunStatus.RUNNING, status=status,
        )
        if status is AgentRunStatus.SUCCEEDED:
            goal_status = CreatorGoalStatus.COMPLETED
            session_status = CreatorSessionStatus.IDLE
            event = "agent.run.completed"
        elif status is AgentRunStatus.FAILED:
            goal_status = CreatorGoalStatus.FAILED
            session_status = CreatorSessionStatus.IDLE
            event = "agent.run.failed"
        else:
            goal_status = CreatorGoalStatus.CANCELLED
            session_status = CreatorSessionStatus.CANCELLED
            event = "agent.run.cancelled"
        self.services.sessions.set_goal_status(
            self.project_id, self.goal_id, goal_status,
        )
        self.services.sessions.append_event(
            self.project_id, self.session_id,
            event_type=event, actor="replica",
            payload={"runId": self.run_id, "goalId": self.goal_id},
        )
        try:
            self.services.sessions.clear_active_run(
                self.project_id, self.session_id,
                expected_run_id=self.run_id, status=session_status,
            )
        except SessionStateConflict:
            # The interrupt path or a startup sweep may already have released
            # the lease and stamped a terminal status (reload during a run
            # marks it CANCELLED). A later successful finish still owns the
            # final word: restore the status without a lease expectation so
            # the project card does not stay "cancelled" after real output.
            try:
                self.services.sessions.set_session_status(
                    self.project_id, self.session_id, session_status,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "replica session status restore failed | project=%s | %s",
                    self.project_id, exc,
                )


def _ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str]) -> None:
    subprocess.run(
        [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args],
        check=True,
        capture_output=True,
    )


def _probe_duration(path: Path) -> float:
    out = subprocess.run(
        [_ffmpeg(), "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
    ).stderr
    for line in out.splitlines():
        if "Duration:" in line:
            h, m, s = line.split("Duration:")[1].split(",")[0].strip().split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    raise RuntimeError(f"cannot probe duration: {path}")


def _read_source(source, work: Path) -> Path:
    if isinstance(source, bytes):
        dest = work / "reference.mp4"
        dest.write_bytes(source)
        return dest
    if source.startswith(("http://", "https://")):
        dest = work / "reference.mp4"
        with httpx.Client(timeout=120, follow_redirects=True) as client:
            dest.write_bytes(client.get(source).content)
        return dest
    raw = source.removeprefix("file://")
    return Path(raw).expanduser()


def _cut_segments(
    src: Path, seg_seconds: float, work: Path,
    max_seconds: float | None = None,
) -> list[dict]:
    total = _probe_duration(src)
    if max_seconds is not None:
        total = min(total, max_seconds)
    seg_seconds = max(0.5, seg_seconds)
    segments = []
    start = 0.0
    i = 0
    while start < total - 0.05:
        end = min(start + seg_seconds, total)
        out = work / f"seg{i}.mp4"
        _run_ffmpeg(
            ["-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src),
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)],
        )
        segments.append({"path": out, "start": start, "end": end})
        start = end
        i += 1
    return segments


def _remux_original(seg: Path, src: Path, start: float, end: float, work: Path) -> Path:
    out = work / f"remux_{seg.stem}.mp4"
    _run_ffmpeg(
        ["-i", str(seg), "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
         "-i", str(src), "-map", "0:v:0", "-map", "1:a:0",
         "-c:v", "copy", "-c:a", "copy", "-shortest", str(out)],
    )
    return out


async def _upload(content: bytes, filename: str, model: str, api_key: str) -> str:
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.get(
            _OSS_POLICY_URL,
            params={"action": "getPolicy", "model": model},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        resp.raise_for_status()
        policy = resp.json()["data"]
    return await upload_file_to_oss(content, filename, policy)


_INSTRUCTION_SYSTEM_PROMPT = (
    "你是视频编辑指令组装器。输入 JSON 含 base(基准约束)、user_prompt(用户意图)、"
    "n_subjects(主体参考图数)、target_ordinals(定向人物映射的主体下标列表，顺序即定向人物图序)、"
    "background_ordinal(背景图序数或 null)。输出唯一一段中文编辑指令："
    "保留 base 的全部约束；逐人映射子句使用实际图序数（主体图1..N，定向人物图N+1..N+K，背景图最后一张）；"
    "每个定向人物必须声明：该角色外观、风格、材质、体型比例与四肢/手脚形态一律以对应主体图为最高优先级，"
    "高于原视频人物的体型与姿态；四肢短粗圆钝、手脚为圆头短肢、无爪子/手指/指甲细节；"
    "禁止长臂长腿、写实手脚与人类皮肤细节，禁止为匹配动作而拉长或变形；"
    "有定向人物时声明未被选中的人物完全保持原样；有背景时加背景替换子句且人物动作、运镜与前景光效不变；"
    "用户意图与 base(模板基准)冲突时以用户意图为准（尤其背景）：background_override=keep 时即使 base 提到背景替换也必须写「保持原背景不变」；"
    "丢弃用户意图中的时长/切段描述；保持原视频动作、节奏、运镜与画面其余部分不变。"
    "不要输出指令以外的任何内容。"
)

# Appended after any composed instruction: the reference image's design is
# authoritative over the source person's anatomy. Without this, edit models
# stretch a chibi character into the dancer's long limbs and add claws.
_STYLE_PRIORITY_CLAUSE = (
    "替换主体的外形、风格、材质、配色与四肢/手脚形态一律以参考图为最高优先级，"
    "严格保持参考图的短圆四肢与圆头手脚，无爪子、无手指、无指甲细节；"
    "禁止长臂长腿、写实手脚与人体皮肤细节；动作节奏与运镜跟随原视频，但身形不得变形或拉长"
)

_BG_INTENT_SYSTEM_PROMPT = (
    "从用户编辑意图中判断背景处理方式：keep = 明确要求保持/不换/保留原背景；"
    "set = 明确要求替换/更换背景或把背景换成某种场景；none = 未提及。"
    "只输出 JSON：{\"background\": \"keep\" | \"set\" | \"none\"}，不要输出其他内容。"
)

_BG_KEEP_HINTS = (
    "不换背景", "背景不变", "保持原背景", "保留原背景", "别换背景",
    "不要换背景", "背景保持", "背景不动",
)
_BG_SET_HINTS = (
    "换背景", "替换背景", "背景换成", "背景改为", "背景替换",
    "更换背景", "改背景",
)


async def _extract_background_intent(text: str) -> str:
    """User intent about the background beats template defaults.

    Returns ``keep`` (drop any template/settings background), ``set``
    (replace), or ``none`` (template behaviour). LLM is the main path;
    a deterministic keyword scan is the fallback.
    """
    normalized = (text or "").strip()
    if not normalized:
        return "none"

    def _fallback() -> str:
        if any(hint in normalized for hint in _BG_KEEP_HINTS):
            return "keep"
        if any(hint in normalized for hint in _BG_SET_HINTS):
            return "set"
        return "none"

    try:
        from models import text_model

        raw = await text_model.chat_completion(
            normalized,
            system_prompt=_BG_INTENT_SYSTEM_PROMPT,
            temperature=0.0,
            timeout=30,
        )
        parsed = json.loads(raw)
        value = str(parsed.get("background") or "none")
        return value if value in {"keep", "set", "none"} else _fallback()
    except Exception:  # noqa: BLE001
        return _fallback()


def _default_instruction(
    base: str, user_prompt: str, n_subjects: int,
    target_ordinals: list[int], has_background: bool,
    background_override: str = "none",
) -> str:
    parts: list[str] = []
    if base:
        parts.append(base)
    if target_ordinals:
        for i, subject in enumerate(target_ordinals):
            parts.append(
                f"将图{n_subjects + i + 1}中的人物替换为图{subject + 1}中的角色，"
                f"该角色外形、风格、材质与四肢/手脚形态一律以图{subject + 1}为最高优先级（高于原人物体型与姿态），"
                "四肢短粗圆钝、手脚为圆头短肢、无爪子无手指，禁止长臂长腿与写实手脚，"
                "禁止为匹配动作而拉长或变形"
            )
        parts.append("未被选中的人物完全保持原样")
    else:
        ref_names = "、".join(f"图{i + 1}" for i in range(n_subjects))
        parts.append(
            f"将视频中的主人公替换为{ref_names}中的主体，主体外形、风格、材质与"
            "四肢/手脚形态以参考图为最高优先级，禁止长臂长腿与写实手脚"
        )
    if has_background:
        parts.append(
            f"将背景替换为图{n_subjects + len(target_ordinals) + 1}中的场景，"
            "人物动作、运镜与前景光效保持不变"
        )
    elif background_override == "keep":
        parts.append(
            "以用户意图为准：保持原背景不变，即使基准约束提及背景替换也不替换背景"
        )
    if user_prompt:
        parts.append(f"用户意图：{user_prompt}")
    parts.append("保持原视频的动作、节奏、运镜与画面其余部分完全不变")
    parts.append(_STYLE_PRIORITY_CLAUSE)
    return "。".join(parts) + "。"


async def _compose_instruction(
    base: str, user_prompt: str, n_subjects: int,
    target_ordinals: list[int], has_background: bool,
    background_override: str = "none",
) -> str:
    fallback = _default_instruction(
        base, user_prompt, n_subjects, target_ordinals, has_background,
        background_override,
    )
    try:
        from models import text_model

        raw = await text_model.chat_completion(
            json.dumps(
                {
                    "base": base,
                    "user_prompt": user_prompt,
                    "n_subjects": n_subjects,
                    "target_ordinals": target_ordinals,
                    "background_ordinal": (
                        n_subjects + len(target_ordinals) + 1
                        if has_background else None
                    ),
                    "background_override": background_override,
                },
                ensure_ascii=False,
            ),
            system_prompt=_INSTRUCTION_SYSTEM_PROMPT,
            temperature=0.0,
            timeout=60,
        )
        composed = raw.strip() or fallback
        if _STYLE_PRIORITY_CLAUSE not in composed:
            composed = f"{composed}。{_STYLE_PRIORITY_CLAUSE}"
        return composed
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica instruction llm failed, fallback | %s", exc)
        return fallback


def _targeted_media(services, project_id, settings, recipe):
    """Resolve targeted person crops and the background scene to base64."""
    targets_b64: list[str] = []
    ordinals: list[int] = []
    background_b64: str | None = None
    if project_id is not None and settings is not None:
        snap = services.projects.read(project_id)
        root = services.projects.project_root(project_id)
        assets = snap.project.assets

        def _bytes(version_id: str) -> bytes | None:
            version = assets.source_versions_by_id.get(version_id)
            if (
                version is None or not version.file_id
                or version.file_id not in assets.files_by_id
            ):
                return None
            return (root / assets.files_by_id[version.file_id].relative_uri).read_bytes()

        for sel in settings.replica_targets:
            data = _bytes(sel.person_version_id)
            if data:
                targets_b64.append(base64.b64encode(data).decode())
                ordinals.append(sel.subject_index)
        if settings.replica_background:
            data = _bytes(settings.replica_background)
            if data:
                background_b64 = base64.b64encode(data).decode()
    if not targets_b64:
        for target in recipe.targets:
            if target.person_ref:
                targets_b64.append(
                    base64.b64encode(
                        Path(target.person_ref).expanduser().read_bytes(),
                    ).decode(),
                )
                ordinals.append(target.subject_index)
    if background_b64 is None and recipe.background_ref:
        background_b64 = base64.b64encode(
            Path(recipe.background_ref).expanduser().read_bytes(),
        ).decode()
    return targets_b64, ordinals, background_b64


def _persist_last_prompt(services, project_id: str, instruction: str) -> None:
    try:
        base = services.projects.read(project_id)
        candidate = base.project.model_dump(mode="json")
        candidate["settings"]["replica_last_prompt"] = instruction
        services.commits.commit(
            base=base, candidate=candidate,
            origin=ChangeOrigin.RUNTIME_TASK, review_policy=ReviewPolicy.AUTO_FIX,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("replica last prompt persist failed | %s", exc)


def _edit_payload(
    model, seg_url, subjects_b64, mode, prompt, seg_seconds,
    targets_b64: list[str] | None = None, background_b64: str | None = None,
):
    refs = [
        {"type": "reference_image", "url": "data:image/jpeg;base64," + b}
        for b in list(subjects_b64) + list(targets_b64 or [])
    ]
    if background_b64:
        mime = "image/png" if background_b64.startswith("iVBORw0KGgo") else "image/jpeg"
        refs.append(
            {"type": "reference_image", "url": f"data:{mime};base64," + background_b64},
        )
    if mode == "narrative_rewrite":
        return {
            "model": model,
            "input": {"prompt": prompt, "media": refs},
            "parameters": {
                "resolution": "720P", "ratio": "adaptive",
                "duration": int(seg_seconds), "audio": True,
                "prompt_extend": False, "watermark": False,
            },
        }
    instruction = prompt
    return {
        "model": model,
        "input": {
            "prompt": instruction,
            "media": ([{"type": "reference_video", "url": seg_url}] if seg_url else []) + refs,
        },
        "parameters": {
            "resolution": "720P", "ratio": "adaptive", "duration": -1,
            "audio": True, "prompt_extend": False, "watermark": False,
        },
    }


async def _generate_segment(
    seg: dict, subjects_b64, recipe, api_key: str, work: Path, prompt: str,
    targets_b64: list[str] | None = None, background_b64: str | None = None,
) -> Path:
    model = recipe.edit_model
    if recipe.mode == "subject_swap":
        seg_url = await _upload(seg["path"].read_bytes(), seg["path"].name, model, api_key)
    else:
        seg_url = ""
    payload = _edit_payload(
        model, seg_url, subjects_b64, recipe.mode, prompt, recipe.segment_seconds,
        targets_b64, background_b64,
    )
    async with httpx.AsyncClient(timeout=120) as client:
        # Provider semaphore follows the global video convention; only the
        # submit is gated, task polling must not hold a slot.
        async with model_slot("video"):
            resp = await client.post(
                model_config.get_video_submit_url(),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "X-DashScope-Async": "enable",
                    "X-DashScope-OssResourceResolve": "enable",
                },
                json=payload,
            )
        resp.raise_for_status()
        task_id = resp.json()["output"]["task_id"]
        for _ in range(120):
            await asyncio.sleep(10)
            q = await client.get(
                model_config.get_video_task_url(task_id),
                headers={"Authorization": f"Bearer {api_key}"},
            )
            out = q.json()["output"]
            if out["task_status"] == "SUCCEEDED":
                dest = work / f"gen_{seg['path'].stem}.mp4"
                dest.write_bytes((await client.get(out["video_url"])).content)
                return dest
            if out["task_status"] in ("FAILED", "CANCELED", "UNKNOWN"):
                raise RuntimeError(f"replica segment task failed: {out}")
    raise RuntimeError("replica segment task timed out")


def _import_segment(services, project_id: str, candidate: dict, path: Path, name: str, duration: float) -> str:
    content = path.read_bytes()
    checksum = hashlib.sha256(content).hexdigest()
    root = services.projects.project_root(project_id)
    relative_uri = f"assets/sources/replica/{path.name}"
    store = AssetFileStore(root)
    store.publish(
        store.stage_bytes(content, staging_id=path.stem),
        relative_uri,
        expected_sha256=checksum,
        expected_size_bytes=len(content),
    )
    file_id = f"replica-file-{path.stem}"
    version_id = f"replica-src-{path.stem}"
    now = datetime.now(UTC).isoformat()
    candidate["assets"]["files_by_id"][file_id] = {
        "file_id": file_id, "kind": "source_original", "relative_uri": relative_uri,
        "sha256": checksum, "size_bytes": len(content), "media_type": "video/mp4",
        "created_at": now,
    }
    candidate["assets"]["source_versions_by_id"][version_id] = {
        "version_id": version_id, "logical_asset_id": f"replica-{path.stem}",
        "name": name, "file_id": file_id, "checksum": checksum,
        "media_kind": "video", "media_type": "video/mp4",
        "duration_seconds": duration, "created_at": now,
    }
    return version_id


def _commit_segment(
    services, project_id: str, index: int, seg: dict,
    produced: Path, duration: float, tps: int,
    instruction: str = "",
    reference_version_ids: list[str] | None = None,
) -> None:
    """Publish one produced segment and commit it onto the timeline alone.

    Incremental commits keep each finished segment visible in the UI while
    the rest still generate, and never carry a stale base across the run.
    The edit creation carries the actual instruction and the reference image
    versions, so the overview panel is as informative as any generated shot.
    """
    # Immutable asset paths must not collide across runs of one project:
    # give every published segment a run-unique name.
    unique = produced.with_name(
        f"{produced.stem}-{uuid.uuid4().hex[:8]}{produced.suffix}",
    )
    produced.rename(unique)
    produced = unique
    base = services.projects.read(project_id)
    candidate = base.project.model_dump(mode="json")
    version_id = _import_segment(
        services, project_id, candidate, produced, f"复刻段{index + 1}", duration,
    )
    start_tick = round(seg["start"] * tps)
    dur_tick = round(duration * tps)
    elements = candidate["timelines"]["items"]["timeline:main"]["elements_by_id"]
    elements[f"replica-{index}"] = {
        "element_id": f"replica-{index}", "label": f"复刻段{index + 1}",
        "span": {"start_tick": start_tick, "duration_tick": dur_tick},
        "location": {},
        "creation": {
            "type": "edit",
            "intent": instruction or "复刻参考片",
            "reason": "replica",
            "original_sound": "preserve",
        },
        "render_source": {
            "type": "source_asset_version", "version_id": version_id,
            "source_in_tick": 0, "source_out_tick": dur_tick,
        },
        "provenance_refs": [
            f"asset-version:{vid}" for vid in (reference_version_ids or [])
        ],
    }
    services.commits.commit(
        base=base, candidate=candidate,
        origin=ChangeOrigin.RUNTIME_TASK, review_policy=ReviewPolicy.AUTO_FIX,
    )
    logger.info(
        "replica segment committed | project=%s | seg=%d | duration=%.1fs",
        project_id, index, duration,
    )


async def _uploaded_media(
    services, project_id: str, wait_seconds: float = 20.0,
    exclude_image_versions: set[str] | None = None,
):
    """Pick up user-uploaded attachments as replica subjects/source.

    The create box uploads images/videos as project source assets right after
    create; poll briefly so we don't race the upload. Images become subject
    references, the first video becomes the source MV. Empty subjects means
    fall back to the recipe defaults.
    """
    deadline = asyncio.get_event_loop().time() + wait_seconds
    source: bytes | None = None
    while True:
        snap = services.projects.read(project_id)
        root = services.projects.project_root(project_id)
        files = snap.project.assets.files_by_id
        subjects: list[bytes] = []
        for version in snap.project.assets.source_versions_by_id.values():
            if not version.file_id or version.file_id not in files:
                continue
            path = root / files[version.file_id].relative_uri
            if version.media_kind == "image":
                if (
                    exclude_image_versions
                    and version.version_id in exclude_image_versions
                ):
                    continue
                # Person crops are extraction artifacts, not user subjects.
                if version.logical_asset_id.startswith("person-"):
                    continue
                subjects.append(path.read_bytes())
            elif version.media_kind == "video" and source is None:
                source = path.read_bytes()
        if subjects or asyncio.get_event_loop().time() >= deadline:
            return subjects, source
        await asyncio.sleep(1)


async def run_replica(
    services,
    template,
    subject_bytes: bytes | None = None,
    subjects_bytes: list[bytes] | None = None,
    source_override: str | None = None,
    source_bytes: bytes | None = None,
    prompt: str = "",
    project_id: str | None = None,
    skip_indices: set[int] | None = None,
    cap_seconds: float | None = None,
) -> str:
    recipe = template.replica
    if recipe is None:
        raise ValueError("模板未携带 replica 配方")
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("请填写 prompt（目标描述），复刻必须由用户 prompt 驱动")
    settings = None
    if project_id is not None:
        try:
            settings = services.projects.read(project_id).project.settings
        except Exception:  # noqa: BLE001
            settings = None
    exclude = (
        {settings.replica_background}
        if settings is not None and settings.replica_background else set()
    )
    if project_id is not None and subjects_bytes is None and source_bytes is None:
        # Attached to an existing project: its uploaded attachments are the
        # intended subjects/source, ahead of the recipe defaults. The image
        # picked as background is not a subject reference.
        subjects_up, source_up = await _uploaded_media(
            services, project_id, wait_seconds=5.0,
            exclude_image_versions=exclude,
        )
        if subjects_up:
            subjects_bytes = subjects_up
        if source_up is not None:
            source_bytes = source_up
    source = source_bytes if source_bytes is not None else (source_override or recipe.source_url)
    if not source:
        raise ValueError("缺少源视频（source_url / sourceUrl / sourceBase64）")
    if subjects_bytes:
        subjects = list(subjects_bytes)
    elif subject_bytes is not None:
        subjects = [subject_bytes]
    else:
        refs = list(recipe.subject_references)
        subjects = [Path(r).expanduser().read_bytes() for r in refs]
    if not subjects:
        raise ValueError("缺少主体参考图（subject_references / subjectBase64 / subjectsBase64）")
    subjects_b64 = [base64.b64encode(s).decode() for s in subjects]
    targets_b64, target_ordinals, background_b64 = _targeted_media(
        services, project_id, settings, recipe,
    )
    if len(subjects_b64) + len(targets_b64) + (1 if background_b64 else 0) > 10:
        raise ValueError("参考图组合超过模型上限 10 张，请减少选择的人物或主体图")
    # The user's own wording outranks the template/settings defaults.
    background_override = await _extract_background_intent(prompt)
    if background_override == "keep":
        background_b64 = None
    elif background_override == "set" and background_b64 is None:
        raise ValueError(
            "用户要求替换背景，但当前没有可用的场景图：请先上传场景图"
            "（或去掉背景替换的要求）",
        )
    # Record which reference images this run used, in display order:
    # targeted person crops, then subject images, then the scene background.
    reference_version_ids: list[str] = []
    if project_id is not None and settings is not None:
        target_ids = [sel.person_version_id for sel in settings.replica_targets]
        scene_bg = settings.replica_background
        subject_ids = [
            version.version_id
            for version in services.projects.read(project_id)
            .project.assets.source_versions_by_id.values()
            if version.media_kind == "image"
            and not version.logical_asset_id.startswith("person-")
            and version.version_id != scene_bg
        ]
        reference_version_ids = [
            *target_ids,
            *subject_ids,
            *(
                [scene_bg]
                if scene_bg and background_override != "keep" else []
            ),
        ]
    api_key = model_config.get_video_api_key() or model_config.get_oss_policy_api_key()

    if project_id is None:
        project_id = (
            f"project-replica-{template.template_id.replace(':', '-')}"
            f"-{uuid.uuid4().hex[:8]}"
        )
        project = Project.new(project_id=project_id, name=f"复刻 · {template.name}", scenario="video_edit")
        project.settings.replica_template_id = template.template_id
        services.projects.create(project)

    _RUNNING[project_id] = asyncio.current_task()
    boundary = _ReplicaRunBoundary(services, project_id)
    if cap_seconds is None:
        cap_seconds = (await _extract_intent([prompt]))["cap_seconds"]
    state = {
        "seq": 0, "prompt": prompt, "cap": cap_seconds,
        "background_override": background_override,
        "instruction": await _compose_instruction(
            recipe.edit_prompt, prompt, len(subjects_b64),
            target_ordinals, background_b64 is not None,
            background_override,
        ),
    }
    try:
        state["seq"] = services.sessions.get_project_session_snapshot(
            project_id,
        ).last_consumed_message_seq
    except Exception:  # noqa: BLE001
        pass
    _say(services, project_id, f"收到，复刻任务启动：{template.name}。")
    work = Path(tempfile.mkdtemp(prefix="replica-"))
    try:
        await boundary.start()
        src = await asyncio.to_thread(_read_source, source, work)
        texts = await asyncio.to_thread(
            _collect_instructions, services, project_id, state,
        )
        if texts:
            state["prompt"] += "。" + "；".join(texts)
            cap = (await _extract_intent(texts))["cap_seconds"]
            if cap is not None:
                state["cap"] = cap
            state["instruction"] = await _compose_instruction(
                recipe.edit_prompt, state["prompt"], len(subjects_b64),
                target_ordinals, background_b64 is not None,
                state["background_override"],
            )
        model_max = video_edit_max_input_seconds(recipe.edit_model)
        seg_seconds = (
            model_max
            if recipe.segment_seconds <= 0
            else min(recipe.segment_seconds, model_max)
        )
        segments = await asyncio.to_thread(
            _cut_segments, src, seg_seconds, work, state["cap"],
        )
        tps = services.projects.read(project_id).project.timelines.items[
            "timeline:main"
        ].ticks_per_second
        logger.info(
            "replica run started | project=%s | segments=%d | subjects=%d | model=%s | mode=%s",
            project_id, len(segments), len(subjects_b64),
            recipe.edit_model, recipe.mode,
        )
        cap_note = f"，仅前 {state['cap']:.0f}s" if state["cap"] else ""
        # Same limit as the global video convention: no replica-specific cap.
        limit = model_config.get_video_concurrency()
        parallel = min(limit, len(segments))
        _say(
            services, project_id,
            f"源片切为 {len(segments)} 段（每段≤{seg_seconds:.0f}s{cap_note}），"
            f"{parallel} 路并行生成，完成一段上一段时间线。",
        )
        gate = asyncio.Semaphore(limit)

        async def _produce(index: int, seg: dict):
            async with gate:
                if skip_indices and index in skip_indices:
                    return None
                # Late chat instructions apply to segments not yet submitted.
                texts = await asyncio.to_thread(
                    _collect_instructions, services, project_id, state,
                )
                if texts:
                    state["prompt"] += "。" + "；".join(texts)
                    cap = (await _extract_intent(texts))["cap_seconds"]
                    if cap is not None:
                        state["cap"] = cap
                    state["instruction"] = await _compose_instruction(
                        recipe.edit_prompt, state["prompt"], len(subjects_b64),
                        target_ordinals, background_b64 is not None,
                        state["background_override"],
                    )
                    _say(services, project_id, "收到新意图：" + "；".join(texts))
                if state["cap"] is not None and seg["start"] >= state["cap"]:
                    return None
                logger.info(
                    "replica edit prompt | project=%s | seg=%d | prompt=%s",
                    project_id, index, state["instruction"],
                )
                produced = await _generate_segment(
                    seg, subjects_b64, recipe, api_key, work,
                    state["instruction"], targets_b64, background_b64,
                )
            if recipe.mode == "subject_swap" and recipe.audio_policy == "remux_origin":
                produced = await asyncio.to_thread(
                    _remux_original, produced, src, seg["start"], seg["end"], work,
                )
            return index, seg, produced, await asyncio.to_thread(_probe_duration, produced)

        tasks = [
            asyncio.create_task(_produce(i, seg))
            for i, seg in enumerate(segments)
        ]
        committed = 0
        try:
            for done in asyncio.as_completed(tasks):
                result = await done
                if result is None:
                    continue
                index, seg, produced, duration = result
                _commit_segment(
                    services, project_id, index, seg, produced, duration, tps,
                    instruction=state["instruction"],
                    reference_version_ids=reference_version_ids,
                )
                committed += 1
                if committed == 1:
                    _persist_last_prompt(
                        services, project_id, state["instruction"],
                    )
                _say(
                    services, project_id,
                    f"复刻段{index + 1} 已上时间线（{committed}/{len(segments)}）。",
                )
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            _say(services, project_id, "复刻已停止，已完成段落保留在时间线。")
            raise
        except Exception as exc:
            for task in tasks:
                task.cancel()
            _say(services, project_id, f"复刻失败：{exc}")
            raise
        _say(
            services, project_id,
            f"复刻完成：{committed} 段已上时间线，可合成成片。",
        )
        await boundary.finish(AgentRunStatus.SUCCEEDED)
        return project_id
    except asyncio.CancelledError:
        # Covers cancels landing in any phase (upload wait, cut, generate).
        await boundary.finish(AgentRunStatus.CANCELLED)
        raise
    except Exception:
        await boundary.finish(AgentRunStatus.FAILED)
        raise
    finally:
        _RUNNING.pop(project_id, None)
        shutil.rmtree(work, ignore_errors=True)