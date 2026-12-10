from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, Literal
from uuid import uuid4

import pytest
import uvicorn
from aiohttp import ClientSession, ClientTimeout, WSMsgType, web
from fastapi import FastAPI

from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.resilience.degradation import get_status
from app.core.utils.request_id import get_request_id
from app.core.utils.time import utcnow
from app.db.models import Account, AccountStatus
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.proxy.load_balancer import AccountSelection
from tests.integration.test_proxy_transient_retry import _extract_events, _overload_sse_event, _success_sse_event

pytestmark = pytest.mark.integration
_PAYLOAD = {"model": "gpt-5.1", "input": "Reply with OK.", "instructions": "Reply briefly."}
_ACTIVE_ID = "overload-r5-active"
_PAUSED_ID = "overload-r5-paused"
Transport = Literal["http", "sse", "websocket"]


@dataclass(frozen=True)
class UpstreamTurn:
    account: str | None
    arrived_at: float
    previous_response_id: str | None
    status: int
    websocket_connection: int | None = None
    terminal_error: str | None = None


@dataclass
class MockUpstream:
    turns: list[UpstreamTurn] = field(default_factory=list)
    arrivals: asyncio.Queue[UpstreamTurn] = field(default_factory=asyncio.Queue)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    hold: bool = False
    refusal_status: int | None = None
    refused_turns_remaining: int = 0
    terminal_overload: bool = False
    websocket_created_frames: bool = False
    websocket_terminal_overload: bool = False
    websocket_connections: int = 0
    websocket_sockets: dict[int, web.WebSocketResponse] = field(default_factory=dict)
    websocket_hold_instructions: str | None = None
    websocket_terminal_waiting: asyncio.Event = field(default_factory=asyncio.Event)
    websocket_terminal_release: asyncio.Event = field(default_factory=asyncio.Event)

    def observe(
        self,
        request: web.Request,
        payload: dict[str, str],
        status: int,
        *,
        websocket_connection: int | None = None,
        terminal_error: str | None = None,
    ) -> None:
        turn = UpstreamTurn(
            request.headers.get("chatgpt-account-id"),
            time.time(),
            payload.get("previous_response_id"),
            status,
            websocket_connection,
            terminal_error,
        )
        self.turns.append(turn)
        self.arrivals.put_nowait(turn)

    async def responses(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.websocket_connections += 1
            connection = self.websocket_connections
            self.websocket_sockets[connection] = ws
            held_terminal: asyncio.Task[None] | None = None
            try:
                async for message in ws:
                    assert message.type == WSMsgType.TEXT
                    payload = json.loads(message.data)
                    response_id = _response_id()
                    error = "server_is_overloaded" if self.websocket_terminal_overload else None
                    self.observe(request, payload, 200, websocket_connection=connection, terminal_error=error)
                    if self.websocket_created_frames:
                        await ws.send_json(
                            {
                                "type": "response.created",
                                "response": {"id": response_id, "object": "response", "status": "in_progress"},
                            }
                        )
                    if error:
                        failure = json.loads(_overload_sse_event(error).removeprefix("data: "))
                        failure["response"]["id"] = response_id
                        await ws.send_json(failure)
                    elif (
                        self.websocket_hold_instructions
                        and payload.get("instructions") == self.websocket_hold_instructions
                    ):
                        assert held_terminal is None
                        held_terminal = asyncio.create_task(self._finish_held_websocket_turn(ws, response_id))
                    else:
                        await ws.send_json(_complete(response_id))
            finally:
                self.websocket_sockets.pop(connection)
                if held_terminal is not None:
                    held_terminal.cancel()
                    await asyncio.gather(held_terminal, return_exceptions=True)
            return ws

        payload = await request.json()
        if self.refusal_status is not None and self.refused_turns_remaining:
            status = self.refusal_status
            self.refused_turns_remaining -= 1
            self.observe(request, payload, status)
            if self.hold:
                await self.release.wait()
            if status == 429:
                return web.json_response(
                    {"error": {"message": "Rate limit exceeded"}},
                    status=429,
                    headers={"Retry-After": "2"},
                )
            return web.json_response(
                {"error": {"code": "server_is_overloaded", "message": "Test upstream overloaded"}},
                status=status,
            )
        self.observe(request, payload, 200)
        if self.hold:
            await self.release.wait()
        if self.terminal_overload:
            return web.Response(text=_overload_sse_event("server_is_overloaded"), content_type="text/event-stream")
        return web.Response(text=_success_sse_event(_response_id()), content_type="text/event-stream")

    async def _finish_held_websocket_turn(self, websocket: web.WebSocketResponse, response_id: str) -> None:
        self.websocket_terminal_waiting.set()
        await self.websocket_terminal_release.wait()
        await websocket.send_json(_complete(response_id))


def _response_id() -> str:
    return f"resp_{uuid4().hex}"


def _complete(response_id: str) -> dict[str, object]:
    return json.loads(_success_sse_event(response_id).removeprefix("data: "))


@dataclass
class Stand:
    url: str
    proxy: FastAPI
    upstream: MockUpstream
    client: ClientSession

    async def turn(
        self,
        transport: Transport,
        *,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
    ) -> tuple[int, dict]:
        payload = dict(_PAYLOAD)
        if previous_response_id is not None:
            payload["previous_response_id"] = previous_response_id
        if prompt_cache_key is not None:
            payload["prompt_cache_key"] = prompt_cache_key
        if transport == "websocket":
            async with (
                asyncio.timeout(16),
                self.client.ws_connect(f"{self.url}/v1/responses") as websocket,
            ):
                await websocket.send_json({"type": "response.create", **payload})
                async for message in websocket:
                    assert message.type == WSMsgType.TEXT
                    body = json.loads(message.data)
                    if body["type"] in ("response.completed", "response.failed", "error"):
                        return body.get("status", 200), body
            raise AssertionError("proxy websocket closed without a terminal event")

        async with self.client.post(
            f"{self.url}/v1/responses",
            json={**payload, "stream": transport == "sse"},
        ) as response:
            if response.content_type != "text/event-stream":
                return response.status, await response.json()
            events = _extract_events((await response.text()).splitlines())
            terminal = [
                event for event in events if event["type"] in ("response.completed", "response.failed", "error")
            ]
            assert len(terminal) == 1, events
            return response.status, terminal[0]

    async def seed_backoff(self, *, remaining: float = 30) -> float:
        service = get_proxy_service_for_app(self.proxy)
        async with SessionLocal() as session:
            account = await session.get(Account, _ACTIVE_ID)
            assert account is not None
        await service._load_balancer.record_error_backoff(account)
        runtime = service._load_balancer._runtime[_ACTIVE_ID]
        assert runtime.error_count == 3
        assert runtime.last_error_at is not None
        # Keep production wall-clock timers and move only the seed observation.
        runtime.last_error_at += remaining - 30
        return runtime.last_error_at + 30

    async def leases(self) -> int:
        balancer = get_proxy_service_for_app(self.proxy)._load_balancer
        return (await balancer.account_pressure_snapshot(_ACTIVE_ID))[1]


@pytest.fixture
async def local_proxy(
    app_instance: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    record_property: Callable[[str, object], None],
) -> AsyncIterator[Stand]:
    encryptor = TokenEncryptor()
    async with SessionLocal() as session:
        session.add_all(
            [
                Account(
                    id=account_id,
                    chatgpt_account_id=account_id,
                    email=f"{account_id}@example.invalid",
                    plan_type="plus",
                    access_token_encrypted=encryptor.encrypt("test-access"),
                    refresh_token_encrypted=encryptor.encrypt("test-refresh"),
                    id_token_encrypted=encryptor.encrypt("test-id"),
                    last_refresh=utcnow(),
                    status=status,
                )
                for account_id, status in (
                    (_ACTIVE_ID, AccountStatus.ACTIVE),
                    (_PAUSED_ID, AccountStatus.PAUSED),
                )
            ]
        )
        await session.commit()
    upstream = MockUpstream()
    app = web.Application()
    app.router.add_route("*", "/backend-api/codex/responses", upstream.responses)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    monkeypatch.setenv("CODEX_LB_UPSTREAM_BASE_URL", f"http://127.0.0.1:{port}/backend-api")
    monkeypatch.setenv("CODEX_LB_UPSTREAM_WEBSOCKET_TRUST_ENV", "false")
    monkeypatch.setenv("CODEX_LB_DASHBOARD_BOOTSTRAP_TOKEN", "r5-local-only-bootstrap")
    get_settings.cache_clear()
    server = uvicorn.Server(uvicorn.Config(app_instance, host="127.0.0.1", port=0, log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise AssertionError("proxy stopped before startup")
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        get_proxy_service_for_app(app_instance)
        async with ClientSession(timeout=ClientTimeout(total=16), trust_env=False) as client:
            started_at = time.time()
            yield Stand(url, app_instance, upstream, client)
            if request.config.getoption("xmlpath"):
                record_property(
                    "upstream_turns",
                    json.dumps(
                        [
                            {
                                "status": turn.status,
                                "elapsed_seconds": round(turn.arrived_at - started_at, 6),
                                "continuation": turn.previous_response_id is not None,
                            }
                            for turn in upstream.turns
                        ]
                    ),
                )
    finally:
        upstream.release.set()
        server.should_exit = True
        try:
            async with asyncio.timeout(15):
                await task
        finally:
            await runner.cleanup()
            get_settings.cache_clear()


async def _configure(
    stand: Stand,
    *,
    budget: float = 10,
    cap: int = 4,
    strategy: str = "usage_weighted",
    transport: Transport = "http",
) -> None:
    async with stand.client.get(f"{stand.url}/api/settings") as response:
        assert response.status == 200
        settings = await response.json()
    settings.update(
        routingStrategy=strategy,
        singleAccountId=_ACTIVE_ID if strategy == "single_account" else None,
        upstreamStreamTransport="websocket" if transport == "websocket" else "http",
        proxyRequestBudgetSeconds=budget,
        httpResponsesStreamRequestBudgetSeconds=budget,
        proxyAccountStreamLimit=cap,
        proxyAccountStreamRecoveryReserve=0,
    )
    async with stand.client.put(f"{stand.url}/api/settings", json=settings) as response:
        assert response.status == 200, await response.text()
        assert (await response.json())["proxyAccountStreamLimit"] == cap


def _error(body: dict) -> dict:
    return body.get("response", body)["error"]


@pytest.mark.parametrize("transport", ["http", "sse", "websocket"])
async def test_backoff_longer_than_budget_returns_typed_deadline(local_proxy: Stand, transport: Transport) -> None:
    await _configure(local_proxy, transport=transport)
    deadline = await local_proxy.seed_backoff()

    status, body = await local_proxy.turn(transport)

    if transport == "http":
        assert status == 503
    error = _error(body)
    assert error["code"] == "transient_backoff", body
    assert error["resets_at"] == math.ceil(deadline), body
    assert local_proxy.upstream.turns == []
    assert get_status()["level"] == "normal"
    assert await local_proxy.leases() == 0


@pytest.mark.parametrize("transport", ["http", "sse", "websocket"])
async def test_pending_turn_waits_for_backoff_and_recovers(local_proxy: Stand, transport: Transport) -> None:
    await _configure(local_proxy, transport=transport)
    deadline = await local_proxy.seed_backoff(remaining=0.9)
    status, body = await local_proxy.turn(transport)

    assert status == 200, body
    (turn,) = local_proxy.upstream.turns
    assert turn.account == _ACTIVE_ID
    assert turn.arrived_at >= deadline
    assert get_status()["level"] == "normal"
    async with SessionLocal() as session:
        paused = await session.get(Account, _PAUSED_ID)
    assert paused is not None and paused.status.value == "paused"


async def test_existing_prompt_cache_affinity_recovers_after_deadline(local_proxy: Stand) -> None:
    await _configure(local_proxy, transport="sse")
    key = "r5-existing-prompt-cache-affinity"
    status, initial = await local_proxy.turn("sse", prompt_cache_key=key)
    assert status == 200 and initial["type"] == "response.completed", initial
    deadline = await local_proxy.seed_backoff(remaining=0.9)
    status, recovered = await local_proxy.turn("sse", prompt_cache_key=key)

    assert status == 200 and recovered["type"] == "response.completed", recovered
    first, second = local_proxy.upstream.turns
    assert first.account == second.account == _ACTIVE_ID
    assert first.arrived_at < deadline <= second.arrived_at


@pytest.mark.parametrize("transport", ["http", "sse", "websocket"])
async def test_mixed_ordinary_and_continuation_turns_wait_for_the_same_owner(
    local_proxy: Stand, transport: Transport
) -> None:
    await _configure(local_proxy, transport=transport)
    status, initial = await local_proxy.turn(transport)
    assert status == 200 and "error" not in initial, initial
    response_id = initial.get("response", initial)["id"]
    await get_proxy_service_for_app(local_proxy.proxy).drain_persistence_tasks(timeout_seconds=5)
    deadline = await local_proxy.seed_backoff(remaining=1.5)

    responses = await asyncio.gather(
        local_proxy.turn(transport, previous_response_id=response_id),
        local_proxy.turn(transport),
    )

    assert all(status == 200 and "error" not in body for status, body in responses), responses
    _, *recovered = local_proxy.upstream.turns
    assert len(recovered) == 2
    assert {turn.previous_response_id for turn in recovered} == {None, response_id}
    assert all(turn.account == _ACTIVE_ID and turn.arrived_at >= deadline for turn in recovered), recovered
    assert get_status()["level"] == "normal"


async def test_single_account_strategy_waits_for_ordinary_backoff(local_proxy: Stand) -> None:
    await _configure(local_proxy, strategy="single_account")
    deadline = await local_proxy.seed_backoff(remaining=0.9)
    status, body = await local_proxy.turn("http")

    assert status == 200, body
    (turn,) = local_proxy.upstream.turns
    assert turn.account == _ACTIVE_ID
    assert turn.arrived_at >= deadline


async def test_live_overload_errors_create_the_backoff(local_proxy: Stand) -> None:
    await _configure(local_proxy)
    local_proxy.upstream.terminal_overload = True
    for _ in range(3):
        _, body = await local_proxy.turn("sse")
        assert _error(body)["code"] == "server_is_overloaded", body
    assert len(local_proxy.upstream.turns) == 3

    balancer = get_proxy_service_for_app(local_proxy.proxy)._load_balancer
    runtime = balancer._runtime[_ACTIVE_ID]
    assert runtime.error_count == 3
    assert runtime.last_error_at is not None
    deadline = runtime.last_error_at + 30
    local_proxy.upstream.terminal_overload = False
    status, body = await local_proxy.turn("http")

    assert status == 503
    assert _error(body)["code"] == "transient_backoff", body
    assert _error(body)["resets_at"] == math.ceil(deadline), body
    assert len(local_proxy.upstream.turns) == 3
    assert get_status()["level"] == "normal"


async def test_retry_after_is_obeyed_for_a_continuation(local_proxy: Stand) -> None:
    await _configure(local_proxy)
    status, initial = await local_proxy.turn("http")
    assert status == 200 and "error" not in initial, initial
    response_id = initial["id"]
    await get_proxy_service_for_app(local_proxy.proxy).drain_persistence_tasks(timeout_seconds=5)

    local_proxy.upstream.refusal_status = 429
    local_proxy.upstream.refused_turns_remaining = 2
    status, body = await local_proxy.turn("http", previous_response_id=response_id)

    assert status == 200 and "error" not in body, body
    _, *attempts = local_proxy.upstream.turns
    assert [turn.status for turn in attempts] == [429, 429, 200]
    assert all(turn.previous_response_id == response_id and turn.account == _ACTIVE_ID for turn in attempts)
    assert all(following.arrived_at - prior.arrived_at >= 2 for prior, following in zip(attempts, attempts[1:]))
    async with SessionLocal() as session:
        account = await session.get(Account, _ACTIVE_ID)
    assert account is not None and account.status == AccountStatus.ACTIVE


async def test_sustained_http_503_is_bounded_and_recovers_on_owner(local_proxy: Stand) -> None:
    await _configure(local_proxy, cap=2)
    status, initial = await local_proxy.turn("http")
    assert status == 200 and "error" not in initial, initial
    response_id = initial["id"]
    await get_proxy_service_for_app(local_proxy.proxy).drain_persistence_tasks(timeout_seconds=5)

    local_proxy.upstream.refusal_status = 503
    local_proxy.upstream.refused_turns_remaining = 100
    local_proxy.upstream.hold = True
    async with asyncio.TaskGroup() as group:
        requests = [group.create_task(local_proxy.turn("http", previous_response_id=response_id))]
        async with asyncio.timeout(5):
            ordinary, owned = await local_proxy.upstream.arrivals.get(), await local_proxy.upstream.arrivals.get()
        assert ordinary.status == 200 and owned.status == 503
        assert owned.previous_response_id == response_id
        requests.extend(group.create_task(local_proxy.turn("http")) for _ in range(4))
        async with asyncio.timeout(5):
            first_ordinary = await local_proxy.upstream.arrivals.get()
        assert first_ordinary.status == 503 and first_ordinary.previous_response_id is None
        requests.extend(group.create_task(local_proxy.turn("http", previous_response_id=response_id)) for _ in range(3))
        local_proxy.upstream.hold = False
        local_proxy.upstream.release.set()
    failed = [request.result() for request in requests]
    assert all(status in (429, 503) and "error" in body for status, body in failed), failed
    _, *attempts = local_proxy.upstream.turns
    assert 2 <= len(attempts) <= 24
    assert all(turn.status == 503 and turn.account == _ACTIVE_ID for turn in attempts)
    assert any(turn.previous_response_id == response_id for turn in attempts)

    balancer = get_proxy_service_for_app(local_proxy.proxy)._load_balancer
    runtime = balancer._runtime[_ACTIVE_ID]
    assert runtime.error_count >= 3
    assert runtime.last_error_at is not None
    previous_error = runtime.last_error_at
    backoff_seconds = min(300, 30 * 2 ** (runtime.error_count - 3))
    deadline = previous_error + backoff_seconds
    mark = len(local_proxy.upstream.turns)
    waiting = await asyncio.gather(local_proxy.turn("http"), local_proxy.turn("http", previous_response_id=response_id))
    assert [_error(body)["code"] for _, body in waiting] == ["transient_backoff", "transient_backoff"]
    assert all(_error(body)["resets_at"] == math.ceil(deadline) for _, body in waiting)
    assert len(local_proxy.upstream.turns) == mark
    assert runtime.last_error_at == previous_error

    # Let the same app continue at its recovery edge without a multi-minute test.
    # Move the observation only after checking the original reported deadline.
    remaining = 1.0
    runtime.last_error_at = time.time() + remaining - backoff_seconds
    local_proxy.upstream.refused_turns_remaining = 0
    status, body = await local_proxy.turn("http", previous_response_id=response_id)

    assert status == 200 and "error" not in body, body
    (recovered,) = local_proxy.upstream.turns[mark:]
    assert recovered.previous_response_id == response_id and recovered.account == _ACTIVE_ID
    assert get_status()["level"] == "normal"


async def test_downstream_cancel_releases_lease_after_upstream_arrival(local_proxy: Stand) -> None:
    await _configure(local_proxy, cap=1)
    local_proxy.upstream.hold = True
    task = asyncio.create_task(local_proxy.turn("sse"))
    try:
        async with asyncio.timeout(5):
            turn = await local_proxy.upstream.arrivals.get()
        assert turn.account == _ACTIVE_ID
        assert await local_proxy.leases() == 1
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with asyncio.timeout(4):
        while await local_proxy.leases():
            await asyncio.sleep(0.01)
    assert len(local_proxy.upstream.turns) == 1

    local_proxy.upstream.hold = False
    status, body = await local_proxy.turn("http")
    assert status == 200, body
    assert len(local_proxy.upstream.turns) == 2


@pytest.mark.parametrize("cap", [1, 2, 4])
async def test_stream_cap_holds_under_competing_connections(
    local_proxy: Stand, cap: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _configure(local_proxy, cap=cap, budget=15)
    balancer = get_proxy_service_for_app(local_proxy.proxy)._load_balancer
    select_account = balancer.select_account
    denied_requests: set[str] = set()
    all_contenders_denied = asyncio.Event()

    @wraps(select_account)
    async def observe_selection(*args: Any, **kwargs: Any) -> AccountSelection:
        selected = await select_account(*args, **kwargs)
        if selected.error_code == "account_stream_cap":
            request_id = get_request_id()
            assert request_id is not None
            denied_requests.add(request_id)
            if len(denied_requests) == 32:
                all_contenders_denied.set()
        return selected

    monkeypatch.setattr(balancer, "select_account", observe_selection)
    local_proxy.upstream.hold = True
    holders: list[asyncio.Task] = []
    contenders: list[asyncio.Task] = []
    try:
        async with asyncio.timeout(5):
            for index in range(cap):
                holders.append(asyncio.create_task(local_proxy.turn("sse", prompt_cache_key=f"holder-{index}")))
                turn = await local_proxy.upstream.arrivals.get()
                assert turn.account == _ACTIVE_ID

        assert await local_proxy.leases() == cap, (
            [(turn.arrived_at, turn.account) for turn in local_proxy.upstream.turns],
            [task.done() for task in holders],
        )
        contenders = [
            asyncio.create_task(local_proxy.turn("sse", prompt_cache_key=f"contender-{index}")) for index in range(32)
        ]
        await asyncio.wait_for(all_contenders_denied.wait(), timeout=12)
        assert len(denied_requests) == 32
        assert await local_proxy.leases() == cap
        assert len(local_proxy.upstream.turns) == cap
    finally:
        for task in contenders:
            task.cancel()
        await asyncio.gather(*contenders, return_exceptions=True)
        local_proxy.upstream.release.set()
        assert all(status == 200 for status, _ in await asyncio.gather(*holders))
    async with asyncio.timeout(3):
        while await local_proxy.leases():
            await asyncio.sleep(0.01)
