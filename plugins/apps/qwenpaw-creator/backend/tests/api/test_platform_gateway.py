# -*- coding: utf-8 -*-
"""Plugin-owned Platform transport: classification and write discipline."""

from __future__ import annotations

import time

import httpx
import pytest

from services import platform_gateway

# The plugin backend runs pytest in strict asyncio mode; mark the module.
pytestmark = pytest.mark.asyncio

VIDEOS = "/api/v1/experience-officer/videos"


def _connection(**overrides):
    base = {
        "account_id": "alice",
        "display_name": "Alice",
        "access_token": "token-a",
        "refresh_token": "refresh-a",
        "connection_id": "conn-1",
    }
    base.update(overrides)
    return base


@pytest.fixture
def transport(monkeypatch):
    """Replace the host store and the HTTP hop; keep the classification."""
    state = {
        "connection": _connection(),
        "response": httpx.Response(200, json={"data": {"items": []}}),
        "refresh": httpx.Response(
            200,
            json={
                "data": {
                    "access_token": "token-b",
                    "refresh_token": "refresh-b",
                    "expires_in": 3600,
                },
            },
        ),
        "save_ok": True,
        "saved": [],
    }
    calls: list[dict] = []

    async def fake_connection():
        return state["connection"]

    async def fake_save(connection, **kwargs):
        state["saved"].append({"connection": connection, **kwargs})
        return state["save_ok"]

    async def fake_request(self, method, url, **kwargs):
        calls.append(
            {
                "method": method,
                "url": str(url),
                "headers": kwargs.get("headers") or {},
                "params": kwargs.get("params"),
                "json": kwargs.get("json"),
            },
        )
        # A list answers the successive calls in order; a single response
        # answers every call (the common case).
        key = "refresh" if "auth/refresh" in str(url) else "response"
        responder = state[key]
        if isinstance(responder, list):
            responder = responder.pop(0) if responder else httpx.Response(500)
        if isinstance(responder, Exception):
            raise responder
        return responder

    monkeypatch.setattr(platform_gateway, "_connection", fake_connection)
    monkeypatch.setattr(platform_gateway, "_save_connection", fake_save)
    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)
    return state, calls


async def test_a_read_returns_the_data_envelope(transport) -> None:
    state, calls = transport
    state["response"] = httpx.Response(
        200,
        json={"data": {"items": [{"id": "sub-1"}]}},
    )

    payload = await platform_gateway.request("GET", VIDEOS, params={"page": 1})

    assert payload == {"items": [{"id": "sub-1"}]}
    assert calls[0]["headers"]["Authorization"] == "Bearer token-a"
    assert calls[0]["params"] == {"page": 1}


async def test_a_missing_connection_asks_the_user_to_connect(
    transport,
) -> None:
    state, calls = transport
    state["connection"] = None

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("GET", VIDEOS)

    assert error.value.code == "account_required"
    assert error.value.status_code == 409
    assert calls == []


async def test_a_connection_without_a_token_asks_to_connect(transport) -> None:
    state, calls = transport
    state["connection"] = _connection(access_token="")

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("GET", VIDEOS)

    assert error.value.code == "account_required"
    assert calls == []


async def test_a_refused_token_is_refreshed_for_the_users_retry(
    transport,
) -> None:
    """The write is refused, so it is refreshed but never replayed."""
    state, calls = transport
    state["response"] = httpx.Response(401, json={"error": {"code": "AUTH"}})

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "credentials_refreshed"
    assert error.value.status_code == 409
    # One refused write, one refresh; the write is never sent twice.
    assert [call["url"] for call in calls] == [
        VIDEOS,
        platform_gateway.REFRESH_PATH,
    ]
    assert calls[1]["json"] == {"refresh_token": "refresh-a"}
    saved = state["saved"][0]
    assert saved["connection"]["access_token"] == "token-b"
    assert saved["connection"]["refresh_token"] == "refresh-b"
    assert saved["expected_account_id"] == "alice"
    assert saved["expected_connection_id"] == "conn-1"


async def test_a_refused_read_is_retried_once_after_a_refresh(
    transport,
) -> None:
    state, calls = transport
    state["response"] = [
        httpx.Response(401, json={"error": {"code": "AUTH"}}),
        httpx.Response(200, json={"data": {"items": [{"id": "sub-1"}]}}),
    ]

    payload = await platform_gateway.request("GET", VIDEOS)

    assert payload == {"items": [{"id": "sub-1"}]}
    assert [call["url"] for call in calls] == [
        VIDEOS,
        platform_gateway.REFRESH_PATH,
        VIDEOS,
    ]
    assert calls[2]["headers"]["Authorization"] == "Bearer token-b"


async def test_a_refused_token_without_a_refresh_token_asks_to_reconnect(
    transport,
) -> None:
    state, calls = transport
    state["connection"] = _connection(refresh_token=None)
    state["response"] = httpx.Response(401, json={"error": {"code": "AUTH"}})

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("GET", VIDEOS)

    assert error.value.code == "auth_required"
    assert [call["url"] for call in calls] == [VIDEOS]


async def test_a_refused_refresh_asks_to_reconnect(transport) -> None:
    state, _calls = transport
    state["response"] = httpx.Response(401, json={"error": {"code": "AUTH"}})
    state["refresh"] = httpx.Response(401, json={"error": {"code": "AUTH"}})

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "auth_required"


async def test_an_invalid_refresh_response_asks_to_reconnect(
    transport,
) -> None:
    state, _calls = transport
    state["response"] = httpx.Response(401, json={"error": {"code": "AUTH"}})
    state["refresh"] = httpx.Response(200, json={"data": {}})

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("GET", VIDEOS)

    assert error.value.code == "auth_required"


async def test_a_refresh_racing_an_account_switch_is_refused(
    transport,
) -> None:
    state, _calls = transport
    state["response"] = httpx.Response(401, json={"error": {"code": "AUTH"}})
    state["save_ok"] = False

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("GET", VIDEOS)

    assert error.value.code == "account_changed"


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_a_switch_before_the_refresh_lock_is_refused(
    transport,
    monkeypatch,
    method,
) -> None:
    """A store that already holds another account must not be used."""
    state, calls = transport
    state["connection"] = _connection(expires_at=time.time() - 5)
    switched = _connection(
        account_id="bob",
        access_token="token-b",
        refresh_token="refresh-b",
        connection_id="conn-2",
        expires_at=time.time() - 5,
    )
    reads = [state["connection"], switched]

    async def sequenced():
        return reads.pop(0) if reads else switched

    monkeypatch.setattr(platform_gateway, "_connection", sequenced)

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request(
            method,
            VIDEOS,
            json={"video_url": "u"},
        )

    assert error.value.code == "account_changed"
    assert error.value.status_code == 409
    # Neither the refresh nor the call itself carried the new owner's token.
    assert calls == []


async def test_a_token_near_expiry_is_refreshed_before_sending(
    transport,
) -> None:
    state, calls = transport
    state["connection"] = _connection(expires_at=time.time() - 5)

    await platform_gateway.request("GET", VIDEOS)

    assert calls[0]["url"] == platform_gateway.REFRESH_PATH
    assert calls[1]["url"] == VIDEOS
    assert calls[1]["headers"]["Authorization"] == "Bearer token-b"


async def test_a_token_far_from_expiry_is_not_refreshed(transport) -> None:
    state, calls = transport
    state["connection"] = _connection(expires_at=time.time() + 3600)

    await platform_gateway.request("GET", VIDEOS)

    assert [call["url"] for call in calls] == [VIDEOS]


async def test_a_failed_pre_refresh_still_tries_the_stored_token(
    transport,
) -> None:
    state, calls = transport
    state["connection"] = _connection(expires_at=time.time() - 5)
    state["refresh"] = httpx.Response(503, text="upstream down")

    await platform_gateway.request("GET", VIDEOS)

    # The expired token is tried anyway; a 401 would then ask to reconnect.
    assert calls[-1]["url"] == VIDEOS
    assert calls[-1]["headers"]["Authorization"] == "Bearer token-a"


async def test_a_concurrent_refresh_result_is_reused(
    transport,
    monkeypatch,
) -> None:
    """Another request may have refreshed while this one waited."""
    state, calls = transport
    state["response"] = [
        httpx.Response(401, json={"error": {"code": "AUTH"}}),
        httpx.Response(200, json={"data": {"items": []}}),
    ]
    reads = [_connection(), _connection(access_token="token-new")]

    async def sequenced():
        return reads.pop(0) if reads else state["connection"]

    monkeypatch.setattr(platform_gateway, "_connection", sequenced)

    await platform_gateway.request("GET", VIDEOS)

    # No refresh spent: the newer stored token was picked up instead.
    assert platform_gateway.REFRESH_PATH not in [call["url"] for call in calls]
    assert calls[-1]["headers"]["Authorization"] == "Bearer token-new"


async def test_a_permission_refusal_is_its_own_code(transport) -> None:
    state, _calls = transport
    state["response"] = httpx.Response(403, json={"error": {"code": "DENY"}})

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("GET", VIDEOS)

    assert error.value.code == "permission_denied"


async def test_a_rate_limit_keeps_the_retry_after(transport) -> None:
    state, _calls = transport
    state["response"] = httpx.Response(
        429,
        headers={"Retry-After": "7"},
        json={"error": {"code": "RATE"}},
    )

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "rate_limited"
    assert error.value.status_code == 429
    assert error.value.retry_after == 7.0


async def test_a_business_refusal_keeps_the_platform_message(
    transport,
) -> None:
    """The platform writes rule text for the user; whitespace is normalized."""
    state, _calls = transport
    state["response"] = httpx.Response(
        400,
        json={
            "error": {
                "code": "ASP.COMM.INVALID_REQUEST",
                "message": "  当前账号未绑定邮箱，无法提交作品  ",
            },
        },
    )

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "rejected"
    assert error.value.status_code == 400
    assert error.value.message == "当前账号未绑定邮箱，无法提交作品"


async def test_an_over_long_message_is_bounded(transport) -> None:
    state, _calls = transport
    state["response"] = httpx.Response(
        400,
        json={"error": {"message": "字" * 500}},
    )

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert len(error.value.message) == platform_gateway.MESSAGE_LIMIT


async def test_a_duplicate_link_is_its_own_code(transport) -> None:
    state, _calls = transport
    state["response"] = httpx.Response(
        409,
        json={
            "error": {
                "code": "ASP.BIZ.EXPERIENCE_OFFICER_VIDEO_DUPLICATE",
                "message": "duplicate",
            },
        },
    )

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "duplicate"
    assert error.value.status_code == 409


async def test_a_server_error_is_unavailable_not_a_rejection(
    transport,
) -> None:
    state, _calls = transport
    state["response"] = httpx.Response(503, text="upstream down")

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "unavailable"
    assert error.value.status_code == 502


async def test_a_refused_connection_is_reported_as_not_sent(transport) -> None:
    state, calls = transport
    state["response"] = httpx.ConnectError("refused")

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "not_sent"
    assert error.value.status_code == 503
    assert len(calls) == 1


async def test_a_lost_response_is_unavailable(transport) -> None:
    """The write may have landed, so it must not be offered as retryable."""
    state, _calls = transport
    state["response"] = httpx.ReadTimeout("read timed out")

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "unavailable"


async def test_a_write_after_an_account_switch_is_refused(transport) -> None:
    state, _calls = transport
    switched = _connection(account_id="bob", connection_id="conn-2")
    original = platform_gateway._connection
    reads = []

    async def _switching():
        reads.append(1)
        # The first read is the pre-flight credential, the second is the
        # post-write check; the store now holds another account.
        return switched if len(reads) > 1 else state["connection"]

    platform_gateway._connection = _switching
    try:
        with pytest.raises(platform_gateway.PlatformGatewayError) as error:
            await platform_gateway.request(
                "POST",
                VIDEOS,
                json={"video_url": "u"},
            )
    finally:
        platform_gateway._connection = original

    assert error.value.code == "account_changed"
    assert error.value.status_code == 409


@pytest.mark.parametrize(
    "path",
    [
        "https://evil.example/api/v1/x",
        "//evil.example/api/v1/x",
        "/api/v1/x?y=1",
        "/api/v1/x#frag",
        "/api/v1/back\\slash",
    ],
)
async def test_a_path_that_could_override_the_host_is_refused(
    transport,
    path,
) -> None:
    _state, calls = transport

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("GET", path)

    assert error.value.code == "invalid_path"
    assert calls == []


async def test_the_default_base_is_production_https() -> None:
    assert platform_gateway.BASE.startswith("https://")
    assert not platform_gateway.BASE.endswith("/")
