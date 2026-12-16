# -*- coding: utf-8 -*-
"""Experience-officer showcase proxy: identity, paging and error mapping."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import showcase_routes
from services import platform_gateway

VIDEOS = "/api/v1/experience-officer/videos"


class _PlatformError(platform_gateway.PlatformGatewayError):
    """A gateway failure the routes must classify."""


def _item(**overrides):
    published = (datetime.now() - timedelta(days=2)).isoformat(
        timespec="seconds",
    )
    item = {
        "id": "sub-1",
        "publish_platform": "douyin",
        "video_url": "https://www.douyin.com/video/7410000000000000001",
        "review_status": "passed",
        "like_count": 64,
        "is_high_quality": True,
        "publish_at": published,
        "created_at": published,
    }
    item.update(overrides)
    return item


@pytest.fixture
def platform_host(monkeypatch):
    app = FastAPI()
    app.include_router(showcase_routes.router)
    gateway = AsyncMock()
    monkeypatch.setattr(platform_gateway, "request", gateway)
    with TestClient(app) as client:
        yield client, gateway


def test_summary_reads_every_page_and_computes_the_conditions(
    platform_host,
    monkeypatch,
) -> None:
    client, service = platform_host
    monkeypatch.setattr(showcase_routes, "PLATFORM_PAGE_SIZE", 2)
    pending = _item(
        id="sub-2",
        review_status="pending",
        is_high_quality=False,
        publish_at=None,
    )
    service.side_effect = [
        {"items": [_item(), pending], "total": 3},
        {"items": [_item(id="sub-3")], "total": 3},
    ]

    body = client.get("/showcase/summary").json()

    assert [row["id"] for row in body["submissions"]] == [
        "sub-1",
        "sub-2",
        "sub-3",
    ]
    # Approved works inside 14 days clear the standard condition, and a
    # high-quality one inside 30 days unlocks the speed-up.
    assert body["conditions"]["normal"]["met"] is True
    assert body["conditions"]["high_quality"]["met"] is True
    assert body["speedup"]["unlocked"] is True
    # No page carried the officer flag, so the summary falls back to True
    # rather than claiming the account is not an officer.
    assert body["is_experience_officer"] is True
    assert service.await_args_list[1].kwargs["params"] == {
        "page": 2,
        "pageSize": 2,
    }


def test_summary_passes_through_an_officer_flag_of_false(
    platform_host,
) -> None:
    """A false flag is reported, not swallowed.

    The panel is not gated on it - submissions are open to any signed-in
    account - but a summary claiming True for a non-officer would be a lie
    the UI could later decide to trust.
    """
    client, service = platform_host
    service.return_value = {
        "items": [_item()],
        "total": 1,
        "is_experience_officer": False,
    }

    body = client.get("/showcase/summary").json()

    assert body["is_experience_officer"] is False


@pytest.mark.parametrize(
    "payload",
    [
        {
            "items": [_item()],
            "total": 1,
            "meta": {"is_experience_officer": False},
        },
        {"items": [_item(is_experience_officer=False)], "total": 1},
    ],
)
def test_the_officer_flag_is_found_wherever_the_platform_puts_it(
    platform_host,
    payload,
) -> None:
    """The envelope does not pin the level, so `meta` and rows count too."""
    client, service = platform_host
    service.return_value = payload

    body = client.get("/showcase/summary").json()

    assert body["is_experience_officer"] is False


def test_a_non_boolean_officer_flag_is_treated_as_unstated(
    platform_host,
) -> None:
    """Only a real bool counts.

    A stringified "false" means the platform did not say, and defaulting to
    True keeps the panel visible instead of hiding it on a type mismatch.
    """
    client, service = platform_host
    service.return_value = {
        "items": [_item()],
        "total": 1,
        "is_experience_officer": "false",
    }

    body = client.get("/showcase/summary").json()

    assert body["is_experience_officer"] is True


def test_a_stringified_total_still_walks_every_page(
    platform_host,
    monkeypatch,
) -> None:
    client, service = platform_host
    monkeypatch.setattr(showcase_routes, "PLATFORM_PAGE_SIZE", 2)
    # `total` is documented as an int; a numeric string must not end the walk
    # after the first full page and silently drop the later submissions.
    service.side_effect = [
        {"items": [_item(), _item(id="sub-2")], "total": "3"},
        {"items": [_item(id="sub-3")], "total": "3"},
    ]

    body = client.get("/showcase/summary").json()

    assert [row["id"] for row in body["submissions"]] == [
        "sub-1",
        "sub-2",
        "sub-3",
    ]
    assert service.await_count == 2


def test_an_unparsable_total_falls_back_to_the_short_page(
    platform_host,
    monkeypatch,
) -> None:
    client, service = platform_host
    monkeypatch.setattr(showcase_routes, "PLATFORM_PAGE_SIZE", 2)
    service.side_effect = [
        {"items": [_item(), _item(id="sub-2")], "total": "unknown"},
        {"items": [_item(id="sub-3")], "total": "unknown"},
    ]

    body = client.get("/showcase/summary").json()

    # No usable total, so the short second page ends the walk with every item.
    assert [row["id"] for row in body["submissions"]] == [
        "sub-1",
        "sub-2",
        "sub-3",
    ]


def test_running_out_of_pages_is_logged_not_silent(
    platform_host,
    monkeypatch,
    caplog,
) -> None:
    client, service = platform_host
    monkeypatch.setattr(showcase_routes, "PLATFORM_PAGE_SIZE", 1)
    monkeypatch.setattr(showcase_routes, "MAX_PAGES", 2)
    # Every page comes back full with more promised behind it, so the walk ends
    # on the page budget instead of on an exhausted list.
    service.return_value = {"items": [_item()], "total": 99}

    with caplog.at_level(
        "WARNING",
        logger="qwenpaw.creator.api.showcase_routes",
    ):
        body = client.get("/showcase/summary").json()

    assert len(body["submissions"]) == 2
    assert "showcase history truncated" in caplog.text


def test_conditions_ignore_stale_and_unpublished_works(platform_host) -> None:
    client, service = platform_host
    stale = _item(
        id="sub-old",
        publish_at=(datetime.now() - timedelta(days=45)).isoformat(),
    )
    unpublished = _item(id="sub-new", publish_at=None)
    service.return_value = {
        "items": [stale, unpublished],
        "total": 2,
    }

    body = client.get("/showcase/summary").json()

    assert body["conditions"]["normal"]["met"] is False
    assert body["conditions"]["high_quality"]["met"] is False
    assert body["speedup"]["unlocked"] is False


def test_a_single_approved_video_inside_the_window_meets_the_standard_tier(
    platform_host,
) -> None:
    client, service = platform_host
    service.return_value = {
        "items": [_item(is_high_quality=False, like_count=3)],
        "total": 1,
    }

    body = client.get("/showcase/summary").json()

    assert body["conditions"]["normal"]["met"] is True
    assert body["conditions"]["high_quality"]["met"] is False
    assert body["speedup"]["unlocked"] is False


def test_submitted_urls_lists_every_link(platform_host) -> None:
    client, service = platform_host
    service.return_value = {
        "items": [_item(), _item(id="sub-2", video_url="https://b23.tv/abc")],
        "total": 2,
    }

    assert client.get("/showcase/submitted-urls").json() == [
        "https://www.douyin.com/video/7410000000000000001",
        "https://b23.tv/abc",
    ]


def test_submit_forwards_the_trimmed_form_and_refreshes(platform_host) -> None:
    client, service = platform_host
    service.side_effect = [
        {"id": "sub-new"},
        {"items": [_item()], "total": 1},
    ]

    response = client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "bilibili",
            "video_url": "  https://b23.tv/abc  ",
            "remark": "  第一条作品  ",
        },
    )

    assert response.status_code == 200
    write = service.await_args_list[0]
    assert write.args == ("POST", VIDEOS)
    assert write.kwargs["json"] == {
        "publish_platform": "bilibili",
        "video_url": "https://b23.tv/abc",
        "remark": "第一条作品",
    }
    assert response.json()["submissions"][0]["id"] == "sub-1"


def test_a_blank_remark_is_left_out_of_the_payload(platform_host) -> None:
    client, service = platform_host
    service.side_effect = [{"id": "sub-new"}, {"items": []}]

    client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "douyin",
            "video_url": "https://www.douyin.com/video/1",
            "remark": "   ",
        },
    )

    write = service.await_args_list[0]
    assert "remark" not in write.kwargs["json"]


@pytest.mark.parametrize(
    "payload",
    [
        {"publish_platform": "kuaishou", "video_url": "https://a.example/1"},
        {"publish_platform": "douyin", "video_url": "ftp://a.example/1"},
        {
            "publish_platform": "douyin",
            "video_url": (
                "https://a.example/" + "x" * showcase_routes.VIDEO_URL_LIMIT
            ),
        },
        {
            "publish_platform": "douyin",
            "video_url": "https://a.example/1",
            "remark": "字" * (showcase_routes.REMARK_LIMIT + 1),
        },
    ],
)
def test_forms_the_platform_would_refuse_are_refused_first(
    platform_host,
    payload,
) -> None:
    client, service = platform_host
    response = client.post("/showcase/submissions", json=payload)
    assert response.status_code == 400
    assert response.json()["code"] == "PLATFORM_SUBMISSION_REJECTED"
    service.assert_not_awaited()


def test_a_duplicate_link_keeps_the_platform_error_code(platform_host) -> None:
    client, service = platform_host
    service.side_effect = _PlatformError(
        "duplicate",
        409,
    )

    response = client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "douyin",
            "video_url": "https://www.douyin.com/video/1",
        },
    )

    assert response.status_code == 409
    assert response.json()["code"] == (
        "ASP.BIZ.EXPERIENCE_OFFICER_VIDEO_DUPLICATE"
    )


def test_platform_business_refusal_message_reaches_the_user(
    platform_host,
) -> None:
    """Keep the platform rule text instead of the generic link hint."""
    client, service = platform_host
    service.side_effect = _PlatformError(
        "rejected",
        400,
        message="当前账号未绑定邮箱，无法提交作品",
    )

    response = client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "douyin",
            "video_url": "https://www.douyin.com/video/1",
        },
    )

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "PLATFORM_SUBMISSION_REJECTED"
    assert body["message"] == "当前账号未绑定邮箱，无法提交作品"


def test_an_expired_login_asks_the_user_to_reconnect(platform_host) -> None:
    client, service = platform_host
    service.side_effect = _PlatformError(
        "auth_required",
        401,
    )

    response = client.get("/showcase/summary")

    assert response.status_code == 409
    assert response.json()["code"] == "PLATFORM_AUTH_REQUIRED"


def test_rate_limits_stay_retryable(platform_host) -> None:
    client, service = platform_host
    service.side_effect = _PlatformError("rate_limited", 429)

    response = client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "douyin",
            "video_url": "https://www.douyin.com/video/1",
        },
    )

    assert response.status_code == 429
    assert response.json()["code"] == "ASP.COMM.RATE_LIMITED"
    assert response.json()["retryable"] is True


def test_a_rate_limit_carries_the_platform_wait_time(platform_host) -> None:
    client, service = platform_host
    service.side_effect = _PlatformError("rate_limited", 429, retry_after=7)

    response = client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "douyin",
            "video_url": "https://www.douyin.com/video/1",
        },
    )

    assert response.status_code == 429
    payload = response.json()
    assert payload["code"] == "ASP.COMM.RATE_LIMITED"
    assert "7 秒" in payload["message"]
    assert payload["details"]["retryAfter"] == 7


def test_a_host_without_the_store_reports_unsupported(platform_host) -> None:
    client, service = platform_host
    service.side_effect = platform_gateway.PlatformGatewayError(
        "host_unsupported",
        409,
    )

    response = client.get("/showcase/summary")

    assert response.status_code == 409
    assert response.json()["code"] == "PLATFORM_HOST_UNSUPPORTED"


def test_a_disconnected_host_fails_with_account_required(
    platform_host,
) -> None:
    client, service = platform_host
    service.side_effect = platform_gateway.PlatformGatewayError(
        "account_required",
        409,
    )

    response = client.get("/showcase/summary")

    assert response.status_code == 409
    assert response.json()["code"] == "PLATFORM_ACCOUNT_REQUIRED"


def test_a_write_that_lands_survives_a_failed_re_read(platform_host) -> None:
    """The re-read only refreshes the view; the stored record is the result."""
    client, service = platform_host
    service.side_effect = [
        {"id": "sub-new", "video_url": "https://b23.tv/abc"},
        platform_gateway.PlatformGatewayError("unavailable", 502),
    ]

    response = client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "bilibili",
            "video_url": "https://b23.tv/abc",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert [row["id"] for row in body["submissions"]] == ["sub-new"]
    # An unreviewed record meets no condition yet.
    assert body["conditions"]["normal"]["met"] is False


def test_a_write_that_lands_without_a_record_returns_an_empty_history(
    platform_host,
) -> None:
    client, service = platform_host
    service.side_effect = [
        {},
        platform_gateway.PlatformGatewayError("unavailable", 502),
    ]

    response = client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "douyin",
            "video_url": "https://www.douyin.com/video/1",
        },
    )

    assert response.status_code == 200
    assert response.json()["submissions"] == []


def test_a_refreshed_credential_asks_for_an_explicit_resubmit(
    platform_host,
) -> None:
    client, service = platform_host
    service.side_effect = platform_gateway.PlatformGatewayError(
        "credentials_refreshed",
        409,
    )

    response = client.post(
        "/showcase/submissions",
        json={
            "publish_platform": "douyin",
            "video_url": "https://www.douyin.com/video/1",
        },
    )

    assert response.status_code == 409
    assert response.json()["code"] == "PLATFORM_CREDENTIALS_REFRESHED"
    assert response.json()["retryable"] is True
