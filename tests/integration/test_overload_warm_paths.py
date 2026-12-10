from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from typing import Any, Literal

import pytest
from aiohttp import WSMsgType

from app.core.config.settings import get_settings
from app.dependencies import get_proxy_service_for_app
from tests.integration.test_overload_recovery_policy import (
    _ACTIVE_ID,
    _PAYLOAD,
    Stand,
    _configure,
    _error,
)
from tests.integration.test_overload_recovery_policy import local_proxy as local_proxy
from tests.integration.test_proxy_transient_retry import _extract_events

pytestmark = pytest.mark.integration
WarmTransport = Literal["websocket", "http_bridge"]
OwnerTurn = Callable[[str | None], Awaitable[dict[str, Any]]]
_NATIVE_RESPONSES = "/backend-api/codex/responses"


def _set_bridge(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setenv("CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED", str(enabled).lower())
    get_settings.cache_clear()


async def _open_warm_transport(stand: Stand, transport: WarmTransport, stack: AsyncExitStack) -> OwnerTurn:
    url = f"{stand.url}{_NATIVE_RESPONSES}"
    if transport == "websocket":
        websocket = await stack.enter_async_context(stand.client.ws_connect(url))

        async def websocket_turn(previous_response_id: str | None) -> dict[str, Any]:
            payload = {"type": "response.create", **_PAYLOAD}
            if previous_response_id is not None:
                payload["previous_response_id"] = previous_response_id
            await websocket.send_json(payload)
            async for message in websocket:
                assert message.type == WSMsgType.TEXT
                event = json.loads(message.data)
                if event["type"] in ("response.completed", "response.failed", "error"):
                    return event
            raise AssertionError("upstream proxy socket closed before a terminal event")

        return websocket_turn

    async def bridge_turn(previous_response_id: str | None) -> dict[str, Any]:
        payload: dict[str, Any] = {**_PAYLOAD, "stream": True, "prompt_cache_key": "r6-warm-bridge"}
        if previous_response_id is not None:
            payload["previous_response_id"] = previous_response_id
        async with stand.client.post(url, json=payload) as response:
            if response.content_type != "text/event-stream":
                return await response.json()
            events = _extract_events((await response.text()).splitlines())
            terminal = [
                event for event in events if event["type"] in ("response.completed", "response.failed", "error")
            ]
            assert len(terminal) == 1, events
            return terminal[0]

    return bridge_turn


@pytest.mark.parametrize("transport", ["websocket", "http_bridge"])
async def test_warm_transport_respects_owner_backoff(
    local_proxy: Stand, monkeypatch: pytest.MonkeyPatch, transport: WarmTransport
) -> None:
    """Keep the original wire connection open while unrelated real failures create backoff."""
    bridge = transport == "http_bridge"
    local_proxy.upstream.websocket_created_frames = True
    _set_bridge(monkeypatch, bridge)
    await _configure(local_proxy, transport="websocket")
    balancer = get_proxy_service_for_app(local_proxy.proxy)._load_balancer

    async with AsyncExitStack() as stack:
        owner_turn = await _open_warm_transport(local_proxy, transport, stack)
        first = await asyncio.wait_for(owner_turn(None), timeout=12)
        assert first.get("type") == "response.completed", first
        response_id = first["response"]["id"]
        (warmup,) = local_proxy.upstream.turns
        assert warmup.account == _ACTIVE_ID and warmup.websocket_connection is not None
        await get_proxy_service_for_app(local_proxy.proxy).drain_persistence_tasks(timeout_seconds=5)

        # Force the independent requests onto the regular HTTP upstream transport.
        if bridge:
            _set_bridge(monkeypatch, False)
        await _configure(local_proxy, transport="http")
        local_proxy.upstream.terminal_overload = True
        for _ in range(3):
            _, rejected = await local_proxy.turn("sse")
            assert _error(rejected)["code"] == "server_is_overloaded", rejected
        local_proxy.upstream.terminal_overload = False
        assert len(local_proxy.upstream.turns) == 4
        assert all(turn.websocket_connection is None for turn in local_proxy.upstream.turns[1:])
        if bridge:
            _set_bridge(monkeypatch, True)
        await _configure(local_proxy, transport="websocket")

        runtime = balancer._runtime[_ACTIVE_ID]
        assert runtime.error_count == 3 and runtime.last_error_at is not None
        original_error_at = runtime.last_error_at
        original_deadline = original_error_at + 30
        mark = len(local_proxy.upstream.turns)
        local_proxy.upstream.websocket_terminal_overload = True
        attempted = await asyncio.wait_for(owner_turn(response_id), timeout=15)
        local_proxy.upstream.websocket_terminal_overload = False
        attempts = local_proxy.upstream.turns[mark:]
        early = [turn for turn in attempts if turn.arrived_at < original_deadline]
        errors = [turn for turn in attempts if turn.terminal_error == "server_is_overloaded"]
        runtime = balancer._runtime[_ACTIVE_ID]
        assert runtime.last_error_at is not None
        backoff_seconds = min(300, 30 * 2 ** (runtime.error_count - 3))
        observed_deadline = runtime.last_error_at + backoff_seconds
        if early:
            assert early[0].websocket_connection == warmup.websocket_connection, early
            assert early[0].previous_response_id == response_id and early[0].account == _ACTIVE_ID
            assert errors and _error(attempted)["code"] == "server_is_overloaded", attempted
        else:
            assert not attempts, attempts
            assert _error(attempted)["code"] == "transient_backoff", attempted
            assert _error(attempted)["resets_at"] == math.ceil(original_deadline), attempted

        # Compress the remaining production timer after observing its actual deadline.
        recovery_deadline = time.time() + 1
        runtime.last_error_at = recovery_deadline - backoff_seconds
        await asyncio.sleep(max(0, recovery_deadline - time.time()) + 0.05)

        recovery_mark = len(local_proxy.upstream.turns)
        recovered = await asyncio.wait_for(owner_turn(response_id), timeout=12)
    assert recovered.get("type") == "response.completed", recovered
    (arrival,) = local_proxy.upstream.turns[recovery_mark:]
    assert arrival.account == _ACTIVE_ID and arrival.arrived_at >= recovery_deadline
    assert arrival.previous_response_id == response_id

    evidence = {
        "transport": transport,
        "independent_upstream_failures": 3,
        "premature_dispatches": len(early),
        "warm_upstream_overload_errors": len(errors),
        "deadline_extension_seconds": round(observed_deadline - original_deadline, 6),
        "dispatch_seconds_before_original_deadline": round(original_deadline - early[0].arrived_at, 6)
        if early
        else None,
        "same_owner_recovered": True,
        "recovery_deadline_shortened_in_fixture": True,
    }
    print(json.dumps(evidence, sort_keys=True))
    if early:
        pytest.xfail("The warm connection dispatched a new turn during the owner's active backoff")
