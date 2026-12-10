# -*- coding: utf-8 -*-
"""Plugin-owned transport for experience-officer Platform calls.

The host connection service owns login, but its refresh only runs when the
host itself calls the community API: on a self-hosted instance with messages
off, an OAuth token can lapse while a valid refresh token sits in the store,
and the host classifies every POST it does not recognise as a plain read (a
business refusal from the Platform would surface as a generic 502 with the
reason dropped). These routes therefore talk to the Platform themselves,
using the bearer token the host already stores and refreshing it through the
same public auth endpoint, so the panel can show the Platform's own rule text
and the deployment can point at platform-pre.

The host module is only read, never extended: ``community_store`` keeps the
credential and this process keeps it in memory - the token is never logged,
returned to the browser, or written anywhere.
"""

from __future__ import annotations

import asyncio
import os
import time
import weakref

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
REFRESH_PATH = "/api/cli/v1/auth/refresh"
# Refresh slightly before expiry so a request never carries a token the
# Platform is about to reject.
EXPIRY_MARGIN_SECONDS = 60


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


async def _save_connection(connection: dict, **kwargs) -> bool:
    """Persist a refreshed credential through the host's atomic save."""
    if _host_store is None:
        raise PlatformGatewayError("host_unsupported", 409)
    try:
        return await _host_store.save_connection(connection, **kwargs)
    except Exception as exc:  # noqa: BLE001 - any store failure is unsupported
        raise PlatformGatewayError("host_unsupported", 409) from exc


# One refresh at a time per event loop: a rotated refresh token reused by a
# second in-flight request would invalidate the first. Keyed by the loop
# object itself - id(loop) is recycled after GC, which can hand a new loop a
# lock a cancelled task left locked - so pytest's per-test loops stay
# isolated without an unbounded dict.
_refresh_locks: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop,
    asyncio.Lock,
] = weakref.WeakKeyDictionary()


def _refresh_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _refresh_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _refresh_locks[loop] = lock
    return lock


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


async def _refresh(connection: dict) -> dict:
    """Exchange the stored refresh token for a fresh access token.

    Serialized per loop and double-checked inside the lock: when another
    in-flight request already refreshed, its result is reused instead of
    spending the (possibly rotated) refresh token a second time. The
    double-check re-confirms the account first: a store that now holds
    another connection must abort the caller's request rather than hand it
    the new owner's token.

    The host keeps its own refresh lock around the same credential, so a
    host-driven refresh can rotate the token just before this exchange. The
    loser fails cleanly - reads retry, writes ask for an explicit retry,
    and a dead refresh token asks for a reconnect - which is the accepted
    cost of refreshing from two owners.
    """
    async with _refresh_lock():
        current = await _connection()
        if not current or not current.get("account_id"):
            raise PlatformGatewayError("account_required", 409)
        if current.get("connection_id") != connection.get("connection_id"):
            raise PlatformGatewayError("account_changed", 409)
        if current.get("access_token") != connection.get("access_token"):
            return current
        refresh_token = current.get("refresh_token")
        if not refresh_token:
            raise PlatformGatewayError("auth_required", 409)
        response = await _send(
            "POST",
            REFRESH_PATH,
            json={"refresh_token": str(refresh_token)},
        )
        _raise_for_status(response)
        tokens = _payload(response)
        access = tokens.get("access_token")
        if not isinstance(access, str) or not access:
            raise PlatformGatewayError("auth_required", 409)
        try:
            expires_in = max(0, int(tokens.get("expires_in") or 0))
        except (TypeError, ValueError):
            expires_in = 0
        updated = dict(current)
        updated["access_token"] = access
        updated["refresh_token"] = tokens.get("refresh_token") or refresh_token
        updated["expires_at"] = (
            time.time() + expires_in if expires_in else None
        )
        saved = await _save_connection(
            updated,
            expected_account_id=str(current["account_id"]),
            expected_connection_id=current.get("connection_id"),
        )
        if not saved:
            # The host switched accounts while the refresh was in flight;
            # the new token belongs to the old one and must not be used.
            raise PlatformGatewayError("account_changed", 409)
        return updated


async def _refresh_if_expiring(connection: dict) -> dict:
    """Refresh ahead of expiry when the store knows the deadline.

    A failed refresh falls back to the stored token: it may still work, and
    a 401 will then decide with the right error code.
    """
    expires = connection.get("expires_at")
    if not isinstance(expires, (int, float)) or isinstance(expires, bool):
        return connection
    if expires > time.time() + EXPIRY_MARGIN_SECONDS:
        return connection
    try:
        return await _refresh(connection)
    except PlatformGatewayError as exc:
        if exc.code == "account_changed":
            # Identity is not a token failure: continuing would send this
            # request under an account the caller never saw.
            raise
        return connection


async def request(
    method: str,
    path: str,
    *,
    params: dict | None = None,
    json: dict | None = None,
) -> dict:
    """Send one Platform call with the host's stored credential.

    Writes are never replayed: a refused token is refreshed once so the
    retry the user makes can succeed, but a submission is never sent twice.
    """
    connection = await _connection()
    if not connection or not connection.get("account_id"):
        raise PlatformGatewayError("account_required", 409)
    if not connection.get("access_token"):
        raise PlatformGatewayError("account_required", 409)
    connection_id = connection.get("connection_id")
    connection = await _refresh_if_expiring(connection)
    response = await _send(
        method,
        path,
        params=params,
        json=json,
        token=str(connection["access_token"]),
    )
    if response.status_code == 401:
        refreshed = await _refresh(connection)
        if method != "GET":
            # The write never reached the Platform; the credential is now
            # ready, so the caller must submit again explicitly.
            raise PlatformGatewayError("credentials_refreshed", 409)
        response = await _send(
            method,
            path,
            params=params,
            json=json,
            token=str(refreshed["access_token"]),
        )
        _raise_for_status(response)
    else:
        _raise_for_status(response)
    if method != "GET":
        # The Platform attributes the write to the token's account; if the
        # host switched accounts mid-flight, the caller must re-confirm
        # instead of showing another account's acknowledgement.
        current = await _connection()
        if not current or current.get("connection_id") != connection_id:
            raise PlatformGatewayError("account_changed", 409)
    return _payload(response)
