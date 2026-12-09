# -*- coding: utf-8 -*-
"""Experience-officer video submissions, proxied through the host connection.

The platform identifies the submitter from the bearer token the QwenPaw host
already stores, so these routes never accept an account id from the browser.
They mirror the summary shape the Credits panel consumes and keep the platform
error codes the UI maps (duplicate link, rate limit, expired login).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Body, Request

from domain.errors import BadRequestError, ConflictError, CreatorError

from .dependencies import CreatorErrorRoute

logger = logging.getLogger("qwenpaw.creator.api.showcase_routes")

router = APIRouter(
    prefix="/showcase",
    tags=["creator-showcase"],
    route_class=CreatorErrorRoute,
)

PLATFORM_VIDEOS = "/api/v1/experience-officer/videos"
PLATFORM_PAGE_SIZE = 100
MAX_PAGES = 10
VIDEO_URL_LIMIT = 1024
REMARK_LIMIT = 2000
PLATFORMS = ("douyin", "bilibili", "xiaohongshu", "wechat_channels")
NORMAL_RECENT_DAYS = 14
HIGH_QUALITY_RECENT_DAYS = 30


class _AccountRequired(ConflictError):
    code = "PLATFORM_ACCOUNT_REQUIRED"


class _HostUnsupported(ConflictError):
    code = "PLATFORM_HOST_UNSUPPORTED"


class _AuthRequired(ConflictError):
    code = "PLATFORM_AUTH_REQUIRED"
    retryable = False


class _DuplicateVideo(ConflictError):
    code = "ASP.BIZ.EXPERIENCE_OFFICER_VIDEO_DUPLICATE"


class _RateLimited(CreatorError):
    status_code = 429
    code = "ASP.COMM.RATE_LIMITED"
    retryable = True


class _SubmissionRejected(BadRequestError):
    code = "PLATFORM_SUBMISSION_REJECTED"


class _PlatformUnavailable(CreatorError):
    status_code = 502
    code = "PLATFORM_UNAVAILABLE"
    retryable = True


def _platform_connection(request: Request):
    """The host owns login, refresh and account-change checks."""
    service = getattr(request.app.state, "community_connection_service", None)
    if not callable(getattr(service, "status", None)) or not callable(
        getattr(service, "community_request", None),
    ):
        raise _HostUnsupported("当前宿主不支持提交体验官作品")
    return service


async def _account(request: Request):
    service = _platform_connection(request)
    status = await service.status(local=True)
    account = (status or {}).get("account") or {}
    if not account.get("id"):
        raise _AccountRequired("请在 QwenPaw 设置中连接 Platform 账号")
    return service, str(account["id"])


def _translate(exc: Exception) -> CreatorError:
    """Map a host connection failure onto the Creator error contract."""
    code = getattr(exc, "code", "")
    status = getattr(exc, "status_code", 502)
    if code in {
        "authorization_expired",
        "permission_not_granted",
        "authorization_refreshed",
        "credentials_rejected",
    }:
        return _AuthRequired("Platform 登录已过期，请重新连接后再试")
    if code == "rate_limited":
        return _RateLimited("提交过于频繁，请稍后再试")
    if code in {"account_changed", "connection_changed"}:
        return _AccountRequired("Platform 账号已变更，请重新连接后再试")
    if code == "showcase_rejected":
        if status == 409:
            return _DuplicateVideo("该视频链接已提交过，请勿重复提交")
        # Platform rule messages (for example "account has no email bound")
        # are written for the end user; keep the generic text as fallback.
        detail = getattr(exc, "message", None)
        if detail:
            return _SubmissionRejected(detail)
        return _SubmissionRejected("作品未通过平台校验，请检查链接与备注")
    return _PlatformUnavailable("Platform 暂时不可用，请稍后再试")


async def _call_platform(
    request: Request,
    method: str,
    *,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
) -> Any:
    service, account_id = await _account(request)
    try:
        return await service.community_request(
            method,
            PLATFORM_VIDEOS,
            account_id=account_id,
            params=params,
            json=json,
        )
    except Exception as exc:  # noqa: BLE001 - sanitized host error codes
        raise _translate(exc) from exc


def _coerce_total(value: Any) -> int | None:
    """Read the platform's `total`, tolerating a numeric string.

    `None` leaves the caller on the short-page heuristic instead of stopping
    the walk: an unparsable total used to end paging after the first full page
    and silently drop every later submission.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _officer_flag(payload: Any) -> bool | None:
    """Read the officer identity the platform attaches to these responses.

    Every experience-officer response carries it except the ops write-back,
    and the envelope does not pin the level, so check the payload itself,
    its ``meta``, then the first row. Only a real bool counts: a missing
    flag stays None, meaning "the platform did not say" - never "not an
    officer", which would hide the panel from an account that is still
    allowed to submit.
    """
    if not isinstance(payload, dict):
        return None
    candidates: list[Any] = [payload.get("is_experience_officer")]
    meta = payload.get("meta")
    if isinstance(meta, dict):
        candidates.append(meta.get("is_experience_officer"))
    rows = payload.get("items")
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        candidates.append(rows[0].get("is_experience_officer"))
    for candidate in candidates:
        if isinstance(candidate, bool):
            return candidate
    return None


async def _fetch_items(
    request: Request,
) -> tuple[list[dict[str, Any]], bool | None]:
    """Read every submitted work, page by page, newest first.

    Also returns the officer identity the platform reports, or None when no
    page stated it.
    """
    items: list[dict[str, Any]] = []
    officer: bool | None = None
    for page in range(1, MAX_PAGES + 1):
        payload = await _call_platform(
            request,
            "GET",
            params={"page": page, "pageSize": PLATFORM_PAGE_SIZE},
        )
        # The first page that states the identity settles it; later pages
        # repeat the same flag.
        if officer is None:
            officer = _officer_flag(payload)
        batch = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(batch, list):
            break
        items.extend(item for item in batch if isinstance(item, dict))
        # A short page is the only reliable end-of-list signal; `total` is a
        # shortcut, so an unusable one must not cut the walk short and drop
        # every later submission. MAX_PAGES still bounds the request count.
        if len(batch) < PLATFORM_PAGE_SIZE:
            break
        total = _coerce_total(payload.get("total"))
        if total is not None and len(items) >= total:
            break
    else:
        # The page budget ran out while the platform still promised more, so
        # this account's history is longer than MAX_PAGES * PLATFORM_PAGE_SIZE.
        # Nothing is lost for officers inside that cap; log it rather than
        # widening the walk on every summary read.
        logger.warning(
            "showcase history truncated at %d pages (%d items)",
            MAX_PAGES,
            len(items),
        )
    return items, officer


def _parse_published(value: Any) -> datetime | None:
    """Platform timestamps are ISO local time without a zone offset."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def _conditions(items: list[dict[str, Any]]) -> dict[str, dict[str, bool]]:
    now = datetime.now()
    recent_passed = 0
    high_quality = False
    for item in items:
        if item.get("review_status") != "passed":
            continue
        published = _parse_published(item.get("publish_at"))
        if published is None:
            continue
        age = now - published
        if timedelta(0) <= age <= timedelta(days=NORMAL_RECENT_DAYS):
            recent_passed += 1
        if (
            timedelta(0) <= age <= timedelta(days=HIGH_QUALITY_RECENT_DAYS)
            and item.get("is_high_quality") is True
        ):
            high_quality = True
    return {
        "normal": {"met": recent_passed > 1},
        "high_quality": {"met": high_quality},
    }


def _summary(
    items: list[dict[str, Any]],
    is_experience_officer: bool | None = None,
) -> dict[str, Any]:
    conditions = _conditions(items)
    return {
        # The panel gates on this: False hides it, while None (an older
        # platform that never states the flag) falls back to True so
        # submissions stay open to any signed-in account, per the documented
        # rule. Both transports read the same field off the same responses.
        "is_experience_officer": (
            True if is_experience_officer is None else is_experience_officer
        ),
        "conditions": conditions,
        "speedup": {"unlocked": conditions["high_quality"]["met"]},
        "submissions": items,
    }


@router.get("/summary")
async def showcase_summary(request: Request) -> dict[str, Any]:
    items, officer = await _fetch_items(request)
    return _summary(items, officer)


@router.get("/submitted-urls")
async def showcase_submitted_urls(request: Request) -> list[str]:
    items, _ = await _fetch_items(request)
    return [
        str(item["video_url"])
        for item in items
        if isinstance(item.get("video_url"), str)
    ]


@router.post("/submissions")
async def showcase_submit(
    request: Request,
    data: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    platform = str(data.get("publish_platform") or "").strip()
    if platform not in PLATFORMS:
        raise _SubmissionRejected("请选择支持的发布平台")
    url = str(data.get("video_url") or "").strip()
    if len(url) > VIDEO_URL_LIMIT:
        raise _SubmissionRejected(f"视频链接超过 {VIDEO_URL_LIMIT} 字符")
    if not url.lower().startswith(("http://", "https://")):
        raise _SubmissionRejected("请填写有效的视频链接")
    remark = str(data.get("remark") or "").strip()
    if len(remark) > REMARK_LIMIT:
        raise _SubmissionRejected(f"备注超过 {REMARK_LIMIT} 字符")
    payload: dict[str, Any] = {
        "publish_platform": platform,
        "video_url": url,
    }
    if remark:
        payload["remark"] = remark
    await _call_platform(request, "POST", json=payload)
    # Return the refreshed summary so the panel and history update in one
    # round trip; the platform submission endpoint only returns one record.
    items, officer = await _fetch_items(request)
    return _summary(items, officer)
