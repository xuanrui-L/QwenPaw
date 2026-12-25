# -*- coding: utf-8 -*-
"""Code-built-in video template presets.

Each template bundles intro/outro caption style, transition style, subtitle
style, colour grade, and edit-plan dials into a single reusable preset that
can be applied at project creation time.

Follows the same immutable-dataclass + registry-dict pattern as
``motion_blueprints.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Literal

from services.project_files.models import (
    DEFAULT_TIMELINE_ID,
    EditPlan,
    EditPlanDesignFloor,
    EditPlanDials,
    Project,
)


@dataclass(frozen=True)
class VideoTemplateDesignFloor:
    opening: str
    transitions: str
    body: str
    ending: str


@dataclass(frozen=True)
class VideoTemplate:
    template_id: str
    name: str
    description: str
    content_type: str
    scenario: Literal["short_drama", "video_edit", "general"]

    opening_caption_blueprint: str
    closing_caption_blueprint: str

    default_transition_kind: str
    transition_blend_seconds: float

    caption_blueprint_order: tuple[str, ...]

    color_grade: str

    energy: Literal["low", "mid", "high"]
    density: Literal["low", "mid", "high"]
    decoration: Literal["low", "mid", "high"]

    design_floor: VideoTemplateDesignFloor

    decoration_catalog: tuple[str, ...]
    frame_blueprint: str

    preview_description: str
    icon_emoji: str
    # Rhythm skeleton handed to the editing director. Built-in presets
    # leave it empty; a user template carries the shot sequence measured
    # from the film it was saved from. Kept last so the frozen dataclass
    # can still declare the required fields above without defaults.
    pacing: str = ""
    # Composer placeholder shown once this template is picked: what to write
    # and what the structure is. Empty falls back to the scenario example.
    prompt_hint: str = ""


def _informal_launch_template() -> VideoTemplate:
    path = (
        Path(__file__).resolve().parents[3]
        / "templates"
        / "cat-launch"
        / "template.json"
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    floor = {
        key: data.pop(f"design_floor_{key}")
        for key in ("opening", "transitions", "body", "ending")
    }
    data["caption_blueprint_order"] = tuple(data["caption_blueprint_order"])
    return VideoTemplate(
        **data,
        design_floor=VideoTemplateDesignFloor(**floor),
        decoration_catalog=(),
        frame_blueprint="",
    )


LEGACY_TEMPLATE_IDS = {"user:cat_launch_v1": "informal_launch"}


_VIDEO_TEMPLATES: dict[str, VideoTemplate] = {
    "informal_launch": _informal_launch_template(),
    "vlog_daily": VideoTemplate(
        template_id="vlog_daily",
        name="日常Vlog",
        description="手写笔记风格字幕 + 溶解转场 + 清新色调，适合日常生活记录",
        content_type="travel",
        scenario="video_edit",
        opening_caption_blueprint="handwritten_note",
        closing_caption_blueprint="glow_breath",
        default_transition_kind="dissolve",
        transition_blend_seconds=0.5,
        caption_blueprint_order=(
            "handwritten_note",
            "glow_breath",
            "stagger_pop",
        ),
        color_grade="vlog_fresh",
        energy="mid",
        density="mid",
        decoration="low",
        design_floor=VideoTemplateDesignFloor(
            opening="1-3秒手写笔记风格标题卡渐入，轻快开场",
            transitions="以溶解(dissolve)为主，偶尔硬切保持节奏",
            body="每个场景一个设计节拍，手写笔记字幕贯穿",
            ending="温暖渐出，手写笔记风格结束卡",
        ),
        decoration_catalog=("bokeh_float", "particle_drift"),
        frame_blueprint="warm_journal",
        preview_description="温暖手写风格，适合日常Vlog",
        icon_emoji="\U0001f4f7",
    ),
    "short_drama_cinematic": VideoTemplate(
        template_id="short_drama_cinematic",
        name="短剧电影感",
        description="水墨揭示字幕 + 黑场转场 + 电影色调，适合剧情短片",
        content_type="short_drama",
        scenario="short_drama",
        opening_caption_blueprint="ink_reveal",
        closing_caption_blueprint="drama_whisper",
        default_transition_kind="fadeblack",
        transition_blend_seconds=0.6,
        caption_blueprint_order=("ink_reveal", "drama_whisper"),
        color_grade="ink_wash",
        energy="low",
        density="mid",
        decoration="mid",
        design_floor=VideoTemplateDesignFloor(
            opening="水墨侧条揭示式标题卡，3秒内建立氛围",
            transitions="黑场淡入淡出(fadeblack)为主，场景间留白呼吸",
            body="每场一个情绪节拍，低语独白式字幕",
            ending="低语独白渐隐，余韵收尾",
        ),
        decoration_catalog=("ink_splash", "ambient_halo"),
        frame_blueprint="kraft_paper",
        preview_description="电影水墨风格，适合短剧叙事",
        icon_emoji="\U0001f3ac",
    ),
    "gaming_neon": VideoTemplate(
        template_id="gaming_neon",
        name="游戏霓虹",
        description="霓虹脉冲字幕 + 像素化转场 + 霓虹色调，适合游戏集锦",
        content_type="gaming",
        scenario="video_edit",
        opening_caption_blueprint="neon_pulse",
        closing_caption_blueprint="brush_strike",
        default_transition_kind="pixelize",
        transition_blend_seconds=0.5,
        caption_blueprint_order=("neon_pulse", "brush_strike", "stagger_pop"),
        color_grade="neon_vivid",
        energy="high",
        density="high",
        decoration="mid",
        design_floor=VideoTemplateDesignFloor(
            opening="霓虹脉冲标题卡，暗底发光震撼开场",
            transitions="像素化(pixelize)为主，高能量切换",
            body="霓虹脉冲字幕贯穿，高潮处墨笔横扫强调",
            ending="墨笔横扫式结束，干脆利落",
        ),
        decoration_catalog=("eq_bars", "grid_pulse", "confetti_drift"),
        frame_blueprint="neon_glow",
        preview_description="霓虹赛博风格，适合游戏高光",
        icon_emoji="\U0001f3ae",
    ),
    "product_showcase": VideoTemplate(
        template_id="product_showcase",
        name="产品展示",
        description="编辑标题字幕 + 淡入淡出 + 冷色调，适合产品宣传片",
        content_type="tutorial",
        scenario="video_edit",
        opening_caption_blueprint="editorial_title",
        closing_caption_blueprint="editorial_title",
        default_transition_kind="fade",
        transition_blend_seconds=0.4,
        caption_blueprint_order=("editorial_title", "precision_subtitle"),
        color_grade="clean_cool",
        energy="mid",
        density="low",
        decoration="low",
        design_floor=VideoTemplateDesignFloor(
            opening="编辑标题左对齐字组，产品名渐入",
            transitions="淡入淡出(fade)，干净不抢镜",
            body="编辑标题配合精密字幕，产品展示节奏",
            ending="编辑标题式收束，品牌感结尾",
        ),
        decoration_catalog=("ambient_halo",),
        frame_blueprint="product_ui",
        preview_description="简洁高端风格，适合产品展示",
        icon_emoji="\U0001f4e6",
    ),
    # Structure template probed from a multi-sketch reversal short
    # (BV1CF8K6aE3u): four beats per sketch, hard cuts between sketches,
    # consequences land as a mirrored reaction. Captions and decoration
    # catalogs stay empty on purpose - the source has no blueprint assets.
    "family_reversal": VideoTemplate(
        template_id="family_reversal",
        name="家长不护短反转小品",
        description=(
            "多段独立反转小品的通用结构：孩子公共场合使坏→路人抗议→"
            "家长赶到却不护短→镜像式后果落地+孩子哭脸收束；每段黄色"
            "字幕重置场景。场景、角色、事件、后果与台词均为可替换槽位"
        ),
        content_type="生活流反转喜剧短剧（多段合集）",
        scenario="short_drama",
        opening_caption_blueprint="",
        closing_caption_blueprint="",
        default_transition_kind="cut",
        transition_blend_seconds=0.2,
        caption_blueprint_order=(),
        color_grade="vlog_fresh",
        energy="high",
        density="high",
        decoration="mid",
        design_floor=VideoTemplateDesignFloor(
            opening=("首段 0–6s：黄色两行字幕立场景+立规矩（地点+孩子使坏" "行为），直接进冲突现场，不做片头"),
            transitions=("段间硬切+新黄色字幕重置；段内正反打驱动对白；" "反转点用家长冷脸特写切孩子反应"),
            body=("每段四拍：使坏→受害者抗议→家长赶到不护短→镜像式后果" "落地+孩子哭脸；给孩子设一句挑衅口头禅跨段复现做记忆点"),
            ending="末段后果落地+孩子哭脸/蔫脸特写收束，不总结不升华",
        ),
        decoration_catalog=(),
        frame_blueprint="",
        preview_description="四拍反转×N 段通用骨架；节奏参考实测 95 镜 / 152s",
        icon_emoji="\U0001f9d2",
        pacing=(
            "参考片实测：整片 95 镜 / 151.96s，平均 1.6s，中位 1.5s；"
            "镜长序列 [1.4s, 0.57s, 2.43s, 1.23s, 1.97s, 2.4s, 2.67s, 0.46s]…。"
            "以上为节奏参考而非镜头数配额：每个生成段的镜头数与分镜帧数"
            "由该段动作拍数决定，不得把整片镜数机械套到单段。"
        ),
        prompt_hint=(
            "例：把熊孩子换成职场实习生。写清每段四拍（使坏→同事抗议"
            "→主管不护短→补偿劳动）和段末蔫脸特写；背景是多段独立反转"
            "小品，段间硬切+黄色字幕重置。"
        ),
    ),
}

_DISPLAY_ORDER = (
    "informal_launch",
    "vlog_daily",
    "short_drama_cinematic",
    "gaming_neon",
    "product_showcase",
    "family_reversal",
)


def list_video_templates() -> list[VideoTemplate]:
    return [
        _VIDEO_TEMPLATES[tid]
        for tid in _DISPLAY_ORDER
        if tid in _VIDEO_TEMPLATES
    ]


def get_video_template(template_id: str) -> VideoTemplate | None:
    return _VIDEO_TEMPLATES.get(
        LEGACY_TEMPLATE_IDS.get(template_id, template_id),
    )


def apply_video_template_to_project(
    project: Project,
    template: VideoTemplate,
    *,
    timeline_id: str | None = None,
) -> Project:
    target_tid = timeline_id or DEFAULT_TIMELINE_ID
    timeline = project.timelines.items.get(target_tid)
    if timeline is None:
        return project

    caption_names = ", ".join(template.caption_blueprint_order)
    concept_parts = [
        f"字幕蓝图: {caption_names}",
    ]
    if template.opening_caption_blueprint:
        concept_parts.append(
            f"片头字幕: {template.opening_caption_blueprint}",
        )
    if template.closing_caption_blueprint:
        concept_parts.append(
            f"片尾字幕: {template.closing_caption_blueprint}",
        )
    concept = " | ".join(concept_parts)

    signature_device = (
        f"默认转场: {template.default_transition_kind}"
        f" ({template.transition_blend_seconds}s)"
    )

    edit_plan = EditPlan(
        concept=concept,
        dials=EditPlanDials(
            energy=template.energy,
            density=template.density,
            decoration=template.decoration,
        ),
        signature_device=signature_device,
        pacing=template.pacing,
        design_floor=EditPlanDesignFloor(
            opening=template.design_floor.opening,
            transitions=template.design_floor.transitions,
            body=template.design_floor.body,
            ending=template.design_floor.ending,
        ),
    )

    updated_timeline = timeline.model_copy(
        update={
            "color_grade": template.color_grade,
            "edit_plan": edit_plan,
        },
    )

    updated_timelines = project.timelines.model_copy(
        update={
            "items": {**project.timelines.items, target_tid: updated_timeline},
        },
    )

    updated_settings = project.settings.model_copy(
        update={"content_type": template.content_type},
    )

    return project.model_copy(
        update={
            "settings": updated_settings,
            "timelines": updated_timelines,
        },
    )
