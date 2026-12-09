# -*- coding: utf-8 -*-
"""Plugin-owned Platform transport: classification and write discipline."""

from __future__ import annotations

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
    }
    calls: list[dict] = []

    async def fake_connection():
        return state["connection"]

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
        response = state["response"]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(platform_gateway, "_connection", fake_connection)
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


async def test_an_expired_token_asks_for_a_reconnect(transport) -> None:
    state, calls = transport
    state["response"] = httpx.Response(401, json={"error": {"code": "AUTH"}})

    with pytest.raises(platform_gateway.PlatformGatewayError) as error:
        await platform_gateway.request("POST", VIDEOS, json={"video_url": "u"})

    assert error.value.code == "auth_required"
    assert error.value.status_code == 409
    # A refused write must not be replayed, so exactly one attempt was made.
    assert len(calls) == 1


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
                "POST", VIDEOS, json={"video_url": "u"}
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
