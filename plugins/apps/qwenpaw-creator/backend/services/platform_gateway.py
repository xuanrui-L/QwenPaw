# -*- coding: utf-8 -*-
"""Plugin-owned transport for experience-officer Platform calls.

The host connection service owns login and token refresh, but it classifies
every POST it does not recognise as a plain read: a business refusal from the
Platform (for example "account has no email bound") would surface as a generic
502 with the reason dropped, and the pre-release host cannot be selected at
all. These routes therefore talk to the Platform themselves, using the bearer
token the host already stores, so the panel can show the Platform's own rule
text and the deployment can point at platform-pre.

The host module is only read, never extended: ``community_store`` keeps the
credential and this process keeps it in memory - the token is never logged,
returned to the browser, or written anywhere.
"""

from __future__ import annotations

import os

import httpx

try:  # The plugin runs inside the host process; older hosts lack the store.
    from qwenpaw.app import community_store as _host_store
except Exception:  # pragma: no cover - exercised via monkeypatch in tests
    _host_store = None

# Production by default; set CREATOR_PLATFORM_BASE to the pre-release host
# (for example https://platform-pre.agentscope.io). QWENPAW_PLATFORM_BASE is
# honoured as a fallback for deployments that already export it.
BASE = (
    os.environ.get("CREATOR_PLATFORM_BASE")
    or os.environ.get("QWENPAW_PLATFORM_BASE")
    or "https://platform.agentscope.io"
).rstrip("/")

TIMEOUT_SECONDS = 15.0
MESSAGE_LIMIT = 200


class PlatformGatewayError(Exception):
    """A Platform failure already classified for the route layer.

    ``code`` is the plugin's own vocabulary (``account_required``,
    ``rejected`` ...); the route layer maps it onto the Creator error
    contract without leaking transport details to the UI.
    """

    def __init__(
        self,
        code: str,
        status_code: int = 502,
        message: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        self.code = code
        self.status_code = status_code
        self.message = message
        self.retry_after = retry_after
        super().__init__(code)


async def _connection() -> dict | None:
    if _host_store is None:
        raise PlatformGatewayError("host_unsupported", 409)
    try:
        return await _host_store.get_connection()
    except Exception as exc:  # noqa: BLE001 - any store failure is unsupported
        raise PlatformGatewayError("host_unsupported", 409) from exc


def _validate_path(path: str) -> None:
    # The path arrives from plugin constants, but a leading slash is also
    # what lets an absolute URL override the configured host, so pin both.
    if (
        not path.startswith("/api/")
        or any(ord(char) < 32 or ord(char) == 127 for char in path)
        or any(char in path for char in "\\?#")
    ):
        raise PlatformGatewayError("invalid_path", 400)


async def _send(
    method: str,
    path: str,
    *,
    params: dict | None = None,
    json: dict | None = None,
    token: str | None = None,
) -> httpx.Response:
    _validate_path(path)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with httpx.AsyncClient(
            base_url=BASE,
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
        ) as client:
            return await client.request(
                method,
                path,
                headers=headers,
                params=params,
                json=json,
            )
    except (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
    ) as exc:
        # The connection was never acquired, so no body reached the Platform.
        raise PlatformGatewayError("not_sent", 503) from exc
    except httpx.RequestError as exc:
        raise PlatformGatewayError("unavailable", 502) from exc


def _body(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _error_message(response: httpx.Response) -> str | None:
    """Platform-authored user message, bounded and whitespace-normalized."""
    error = _body(response).get("error")
    raw = error.get("message") if isinstance(error, dict) else None
    if not isinstance(raw, str):
        return None
    return " ".join(raw.split())[:MESSAGE_LIMIT] or None


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        return None


def _raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if response.is_success:
        return
    if status == 401:
        raise PlatformGatewayError("auth_required", 409)
    if status == 403:
        raise PlatformGatewayError("permission_denied", 409)
    if status == 429:
        raise PlatformGatewayError(
            "rate_limited",
            429,
            retry_after=_retry_after(response),
        )
    if status >= 500:
        raise PlatformGatewayError("unavailable", 502)
    if status == 409:
        raise PlatformGatewayError(
            "duplicate",
            409,
            message=_error_message(response),
        )
    raise PlatformGatewayError(
        "rejected",
        400,
        message=_error_message(response),
    )


def _payload(response: httpx.Response) -> dict:
    payload = _body(response).get("data")
    return payload if isinstance(payload, dict) else {}


async def request(
    method: str,
    path: str,
    *,
    params: dict | None = None,
    json: dict | None = None,
) -> dict:
    """Send one Platform call with the host's stored credential.

    Writes are never replayed: a refused token or a lost connection raises
    instead of retrying, so a submission cannot be sent twice.
    """
    connection = await _connection()
    if not connection or not connection.get("account_id"):
        raise PlatformGatewayError("account_required", 409)
    token = connection.get("access_token")
    if not token:
        raise PlatformGatewayError("account_required", 409)
    connection_id = connection.get("connection_id")
    response = await _send(
        method,
        path,
        params=params,
        json=json,
        token=str(token),
    )
    _raise_for_status(response)
    if method != "GET":
        # The Platform attributes the write to the token's account; if the
        # host switched accounts mid-flight, the caller must re-confirm
        # instead of showing another account's acknowledgement.
        current = await _connection()
        if not current or current.get("connection_id") != connection_id:
            raise PlatformGatewayError("account_changed", 409)
    return _payload(response)
