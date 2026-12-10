from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any, Literal

import pytest
from aiohttp import ClientWebSocketResponse, WSMsgType
from sqlalchemy import select

from app.core.clients.proxy_websocket import ArchivingUpstreamWebSocket
from app.core.config.settings import get_settings
from app.db.models import ApiKeyUsageReservation
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.proxy._service.support import _WebSocketRequestState
from app.modules.proxy.load_balancer import AccountSelection, LoadBalancer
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
_NATIVE_RESPONSES = "/backend-api/codex/responses"
_HELD_INSTRUCTIONS = "Hold the prior upstream turn open."
_RACING_INSTRUCTIONS = "Check owner backoff after admission."


def _set_bridge(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setenv("CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED", str(enabled).lower())
    get_settings.cache_clear()


@dataclass
class WarmClient:
    stand: Stand
    websocket: ClientWebSocketResponse | None

    async def send_websocket(self, previous_response_id: str | None, instructions: str) -> None:
        assert self.websocket is not None
        payload = {"type": "response.create", **_PAYLOAD, "instructions": instructions}
        if previous_response_id is not None:
            payload["previous_response_id"] = previous_response_id
        await self.websocket.send_json(payload)

    async def websocket_terminal(self) -> dict[str, Any]:
        assert self.websocket is not None
        async for message in self.websocket:
            assert message.type == WSMsgType.TEXT
            event = json.loads(message.data)
            if event["type"] in ("response.completed", "response.failed", "error"):
                return event
        raise AssertionError("downstream socket closed before a terminal event")

    async def turn(
        self, previous_response_id: str | None, *, instructions: str = _PAYLOAD["instructions"]
    ) -> dict[str, Any]:
        if self.websocket is not None:
            await self.send_websocket(previous_response_id, instructions)
            return await self.websocket_terminal()
        payload: dict[str, Any] = {
            **_PAYLOAD,
            "instructions": instructions,
            "stream": True,
            "prompt_cache_key": "r7-warm-bridge",
        }
        if previous_response_id is not None:
            payload["previous_response_id"] = previous_response_id
        async with self.stand.client.post(f"{self.stand.url}{_NATIVE_RESPONSES}", json=payload) as response:
            if response.content_type != "text/event-stream":
                return await response.json()
            events = _extract_events((await response.text()).splitlines())
            terminal = [
                event for event in events if event["type"] in ("response.completed", "response.failed", "error")
            ]
            assert len(terminal) == 1, events
            return terminal[0]


async def _open_warm_transport(stand: Stand, transport: WarmTransport, stack: AsyncExitStack) -> WarmClient:
    if transport == "websocket":
        websocket = await stack.enter_async_context(stand.client.ws_connect(f"{stand.url}{_NATIVE_RESPONSES}"))
        return WarmClient(stand, websocket)
    return WarmClient(stand, None)


async def _configure_warm(stand: Stand, monkeypatch: pytest.MonkeyPatch, transport: WarmTransport) -> None:
    stand.upstream.websocket_created_frames = True
    monkeypatch.setenv("CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_REQUEST_BUDGET_SECONDS", "8")
    _set_bridge(monkeypatch, transport == "http_bridge")
    await _configure(stand, transport="websocket")


async def _update_settings(stand: Stand, **updates: Any) -> None:
    async with stand.client.get(f"{stand.url}/api/settings") as response:
        assert response.status == 200
        settings = await response.json()
    async with stand.client.put(f"{stand.url}/api/settings", json={**settings, **updates}) as response:
        assert response.status == 200, await response.text()
        updated = await response.json()
    assert {key: updated[key] for key in updates} == updates


@pytest.fixture
async def warm_client(
    local_proxy: Stand, monkeypatch: pytest.MonkeyPatch, transport: WarmTransport
) -> AsyncIterator[WarmClient]:
    await _configure_warm(local_proxy, monkeypatch, transport)
    async with AsyncExitStack() as stack:
        yield await _open_warm_transport(local_proxy, transport, stack)


def _balancer(stand: Stand) -> LoadBalancer:
    return get_proxy_service_for_app(stand.proxy)._load_balancer


async def _warm_up(client: WarmClient) -> tuple[str, int]:
    first = await asyncio.wait_for(client.turn(None), timeout=12)
    assert first.get("type") == "response.completed", first
    (warmup,) = client.stand.upstream.turns
    assert warmup.account == _ACTIVE_ID and warmup.websocket_connection is not None
    await get_proxy_service_for_app(client.stand.proxy).drain_persistence_tasks(timeout_seconds=5)
    return first["response"]["id"], warmup.websocket_connection


async def _arm_backoff(stand: Stand, monkeypatch: pytest.MonkeyPatch, *, bridge: bool) -> float:
    # Put independent requests on plain HTTP to preserve the warm upstream connection.
    _set_bridge(monkeypatch, False)
    await _configure(stand, transport="http")
    previous_turn_count = len(stand.upstream.turns)
    stand.upstream.terminal_overload = True
    try:
        for _ in range(3):
            _, rejected = await stand.turn("sse")
            assert _error(rejected)["code"] == "server_is_overloaded", rejected
    finally:
        stand.upstream.terminal_overload = False
        _set_bridge(monkeypatch, bridge)
        await _configure(stand, transport="websocket")
    failures = stand.upstream.turns[previous_turn_count:]
    assert len(failures) == 3 and all(turn.websocket_connection is None for turn in failures)
    runtime = _balancer(stand)._runtime[_ACTIVE_ID]
    assert runtime.error_count == 3 and runtime.last_error_at is not None
    return runtime.last_error_at + 30


def _set_remaining_backoff(stand: Stand, remaining: float) -> float:
    deadline = time.time() + remaining
    _balancer(stand)._runtime[_ACTIVE_ID].last_error_at = deadline - 30
    return deadline


def _assert_backoff_unchanged(stand: Stand, deadline: float) -> None:
    runtime = _balancer(stand)._runtime[_ACTIVE_ID]
    assert runtime.error_count == 3 and runtime.last_error_at is not None
    assert runtime.last_error_at + 30 == deadline


def _assert_typed_refusal(result: dict[str, Any], deadline: float) -> None:
    assert result.get("type") != "response.completed", result
    assert _error(result)["code"] == "transient_backoff", result
    assert _error(result)["resets_at"] == math.ceil(deadline), result


async def _assert_leases(stand: Stand, *, stream_leases: int) -> None:
    balancer = _balancer(stand)
    async with asyncio.timeout(4):
        while (await balancer.account_pressure_snapshot(_ACTIVE_ID))[:2] != (0, stream_leases):
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("transport", ["websocket", "http_bridge"])
@pytest.mark.parametrize("within_budget", [True, False], ids=["waits", "budget-exhausted"])
async def test_warm_transport_respects_owner_backoff(
    warm_client: WarmClient,
    monkeypatch: pytest.MonkeyPatch,
    transport: WarmTransport,
    within_budget: bool,
) -> None:
    stand = warm_client.stand
    response_id, warm_connection = await _warm_up(warm_client)
    deadline = await _arm_backoff(stand, monkeypatch, bridge=transport == "http_bridge")
    mark = len(stand.upstream.turns)
    if within_budget:
        deadline = _set_remaining_backoff(stand, 2)
    else:
        stand.upstream.websocket_terminal_overload = True
        try:
            refused = await asyncio.wait_for(warm_client.turn(response_id), timeout=15)
        finally:
            stand.upstream.websocket_terminal_overload = False
        assert not stand.upstream.turns[mark:]
        _assert_typed_refusal(refused, deadline)
        _assert_backoff_unchanged(stand, deadline)
        await _assert_leases(stand, stream_leases=int(transport == "websocket"))
        deadline = _set_remaining_backoff(stand, 2)

    recovered = await asyncio.wait_for(warm_client.turn(response_id), timeout=12)
    assert recovered.get("type") == "response.completed", recovered
    (arrival,) = stand.upstream.turns[mark:]
    assert arrival.arrived_at >= deadline
    assert arrival.account == _ACTIVE_ID and arrival.websocket_connection == warm_connection
    assert arrival.previous_response_id == response_id
    await _assert_leases(stand, stream_leases=int(transport == "websocket"))


@pytest.mark.parametrize("transport", ["websocket", "http_bridge"])
async def test_warm_late_backoff_releases_only_the_unsent_turn(
    warm_client: WarmClient, monkeypatch: pytest.MonkeyPatch, transport: WarmTransport
) -> None:
    stand = warm_client.stand
    bridge = transport == "http_bridge"
    if bridge:
        await _update_settings(stand, httpResponsesSessionBridgeRequestBudgetSeconds=25)
    response_id, warm_connection = await _warm_up(warm_client)
    stand.upstream.websocket_hold_instructions = _HELD_INSTRUCTIONS
    service = get_proxy_service_for_app(stand.proxy)
    acquire_admission = service._acquire_request_state_response_create_admission
    admission_waiting = asyncio.Event()
    release_admission = asyncio.Event()

    async def suspend_admission(request_state: _WebSocketRequestState, **kwargs: Any) -> None:
        assert request_state.request_text is not None
        if json.loads(request_state.request_text).get("instructions") == _RACING_INSTRUCTIONS:
            admission_waiting.set()
            await release_admission.wait()
        await acquire_admission(request_state, **kwargs)

    monkeypatch.setattr(service, "_acquire_request_state_response_create_admission", suspend_admission)
    async with asyncio.TaskGroup() as tasks:
        sibling = None
        if warm_client.websocket is not None:
            await warm_client.send_websocket(response_id, _HELD_INSTRUCTIONS)
        else:
            sibling = tasks.create_task(warm_client.turn(response_id, instructions=_HELD_INSTRUCTIONS))
        try:
            await asyncio.wait_for(stand.upstream.websocket_terminal_waiting.wait(), timeout=6)
            accepted = stand.upstream.turns[-1]
            assert accepted.account == _ACTIVE_ID and accepted.websocket_connection == warm_connection
            if bridge:
                # The sibling has already captured its longer budget. Its own
                # deadline must remain open after the racing turn is refused.
                await _update_settings(stand, httpResponsesSessionBridgeRequestBudgetSeconds=8)
            racing = tasks.create_task(warm_client.turn(response_id, instructions=_RACING_INSTRUCTIONS))
            await asyncio.wait_for(admission_waiting.wait(), timeout=6)
            deadline = await _arm_backoff(stand, monkeypatch, bridge=bridge)
            before_refusal = len(stand.upstream.turns)
            release_admission.set()
            refused = await asyncio.wait_for(racing, timeout=12)
            _assert_typed_refusal(refused, deadline)
            assert len(stand.upstream.turns) == before_refusal
            _assert_backoff_unchanged(stand, deadline)
            assert sibling is None or not sibling.done()
        finally:
            release_admission.set()
            stand.upstream.websocket_terminal_release.set()

        if sibling is None:
            completed = await asyncio.wait_for(warm_client.websocket_terminal(), timeout=6)
        else:
            completed = await asyncio.wait_for(sibling, timeout=6)
    assert completed.get("type") == "response.completed", completed
    assert len(stand.upstream.turns) == before_refusal
    await _assert_leases(stand, stream_leases=int(transport == "websocket"))

    after_sibling = await asyncio.wait_for(warm_client.turn(completed["response"]["id"]), timeout=12)
    assert after_sibling.get("type") == "response.completed", after_sibling
    assert stand.upstream.turns[-1].websocket_connection == warm_connection


async def _enable_quota_reservations(stand: Stand) -> str:
    async with stand.client.post(
        f"{stand.url}/api/api-keys/",
        json={
            "name": "r7-warm-cancellation",
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 10_000_000}],
        },
    ) as response:
        assert response.status == 200, await response.text()
        key = await response.json()
    await _update_settings(stand, apiKeyAuthEnabled=True)
    stand.client.headers["Authorization"] = f"Bearer {key['key']}"
    return key["id"]


async def _reserved_usage(key_id: str) -> set[str]:
    async with SessionLocal() as session:
        result = await session.scalars(
            select(ApiKeyUsageReservation.id).where(
                ApiKeyUsageReservation.api_key_id == key_id,
                ApiKeyUsageReservation.status == "reserved",
            )
        )
        return set(result)


@pytest.mark.parametrize("transport", ["websocket", "http_bridge"])
async def test_cancel_warm_backoff_wait_settles_without_dispatch(
    local_proxy: Stand, monkeypatch: pytest.MonkeyPatch, transport: WarmTransport
) -> None:
    stand = local_proxy
    await _configure_warm(stand, monkeypatch, transport)
    key_id = await _enable_quota_reservations(stand)
    balancer = _balancer(stand)
    lookup_backoff = balancer.transient_dispatch_backoff
    backoff_observed = asyncio.Event()

    def observe_backoff(account_id: str) -> AccountSelection | None:
        selection = lookup_backoff(account_id)
        if account_id == _ACTIVE_ID and selection is not None:
            backoff_observed.set()
        return selection

    async with AsyncExitStack() as stack:
        client = await _open_warm_transport(stand, transport, stack)
        response_id, _ = await _warm_up(client)
        await _arm_backoff(stand, monkeypatch, bridge=transport == "http_bridge")
        assert not await _reserved_usage(key_id)
        deadline = _set_remaining_backoff(stand, 4)
        mark = len(stand.upstream.turns)
        monkeypatch.setattr(balancer, "transient_dispatch_backoff", observe_backoff)

        async with asyncio.TaskGroup() as tasks:
            waiting = None
            if client.websocket is not None:
                await client.send_websocket(response_id, _PAYLOAD["instructions"])
            else:
                waiting = tasks.create_task(client.turn(response_id))
            await asyncio.wait_for(backoff_observed.wait(), timeout=4)
            assert time.time() < deadline
            (reservation,) = await _reserved_usage(key_id)
            if client.websocket is not None:
                await asyncio.wait_for(client.websocket.close(), timeout=5)
            else:
                assert waiting is not None
                waiting.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiting

        async with asyncio.timeout(5):
            while reservation in await _reserved_usage(key_id):
                await asyncio.sleep(0.01)
        _assert_backoff_unchanged(stand, deadline)
        await _assert_leases(stand, stream_leases=0)
        await asyncio.sleep(max(0, deadline - time.time()) + 0.1)
        assert len(stand.upstream.turns) == mark


@pytest.mark.parametrize("transport", ["websocket", "http_bridge"])
async def test_backoff_after_dispatch_admission_keeps_accepted_turn(
    warm_client: WarmClient, monkeypatch: pytest.MonkeyPatch, transport: WarmTransport
) -> None:
    stand = warm_client.stand
    response_id, warm_connection = await _warm_up(warm_client)
    original_send = ArchivingUpstreamWebSocket.send_text
    dispatch_admitted = asyncio.Event()
    release_send = asyncio.Event()

    async def hold_admitted_send(socket: ArchivingUpstreamWebSocket, text: str) -> None:
        if json.loads(text).get("instructions") == _RACING_INSTRUCTIONS:
            dispatch_admitted.set()
            await release_send.wait()
        await original_send(socket, text)

    monkeypatch.setattr(ArchivingUpstreamWebSocket, "send_text", hold_admitted_send)
    async with asyncio.TaskGroup() as tasks:
        accepted = tasks.create_task(warm_client.turn(response_id, instructions=_RACING_INSTRUCTIONS))
        try:
            await asyncio.wait_for(dispatch_admitted.wait(), timeout=6)
            deadline = await stand.seed_backoff()
            assert len(stand.upstream.turns) == 1
        finally:
            release_send.set()
        result = await asyncio.wait_for(accepted, timeout=6)

    assert result.get("type") == "response.completed", result
    _, arrival = stand.upstream.turns
    assert arrival.arrived_at < deadline
    assert arrival.previous_response_id == response_id
    assert arrival.account == _ACTIVE_ID and arrival.websocket_connection == warm_connection
    await _assert_leases(stand, stream_leases=int(transport == "websocket"))


@pytest.mark.parametrize("transport", ["websocket", "http_bridge"])
async def test_upstream_reconnect_obeys_bound_owner_backoff(
    warm_client: WarmClient, monkeypatch: pytest.MonkeyPatch, transport: WarmTransport
) -> None:
    stand = warm_client.stand
    response_id, warm_connection = await _warm_up(warm_client)
    await stand.upstream.websocket_sockets[warm_connection].close()
    await _arm_backoff(stand, monkeypatch, bridge=transport == "http_bridge")
    mark = len(stand.upstream.turns)
    deadline = _set_remaining_backoff(stand, 2)

    result = await asyncio.wait_for(warm_client.turn(response_id), timeout=12)

    assert result.get("type") == "response.completed", result
    (arrival,) = stand.upstream.turns[mark:]
    assert arrival.arrived_at >= deadline
    assert arrival.previous_response_id == response_id and arrival.account == _ACTIVE_ID
    assert arrival.websocket_connection is not None and arrival.websocket_connection != warm_connection
    await _assert_leases(stand, stream_leases=int(transport == "websocket"))
