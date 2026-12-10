from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

import pytest
import uvicorn
from aiohttp import ClientSession, ClientTimeout, WSMsgType, web
from fastapi import FastAPI

from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.resilience.degradation import get_status
from app.core.utils.time import utcnow
from app.db.models import Account, AccountStatus
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from tests.integration.test_proxy_transient_retry import _extract_events, _success_sse_event

pytestmark = pytest.mark.integration
_NATIVE_ROUTE = "/backend-api/codex/responses"
_MODEL = "gpt-6.2-sol"
_ACTIVE = "native-backoff-active"
_PAUSED = "native-backoff-paused"
_TERMINAL_EVENTS = {"response.completed", "response.failed", "error"}
Transport = Literal["post", "websocket"]


@dataclass(frozen=True)
class UpstreamTurn:
    account: str | None
    model: str
    received_at: float


@dataclass
class NativeProxy:
    url: str
    app: FastAPI
    client: ClientSession
    upstream_turns: list[UpstreamTurn]

    async def configure(self, strategy: str) -> str:
        async with self.client.post(
            f"{self.url}/api/api-keys/", json={"name": "native-backoff-fixture", "allowedModels": [_MODEL]}
        ) as key_response:
            assert key_response.status == 200
            api_key = (await key_response.json())["key"]
        async with self.client.get(f"{self.url}/api/settings") as settings_response:
            assert settings_response.status == 200
            settings = await settings_response.json()
        settings.update(
            apiKeyAuthEnabled=True,
            stickyThreadsEnabled=True,
            routingStrategy=strategy,
            upstreamStreamTransport="websocket",
            httpDownstreamTransportPolicy="smart",
            proxyRequestBudgetSeconds=10,
            httpResponsesStreamRequestBudgetSeconds=10,
            proxyAccountResponseCreateLimit=8,
            proxyAccountStreamLimit=32,
            proxyAccountStreamRecoveryReserve=1,
        )
        async with self.client.put(f"{self.url}/api/settings", json=settings) as updated:
            assert updated.status == 200, await updated.text()
            state = await updated.json()
            assert {key: state[key] for key in ("routingStrategy", "upstreamStreamTransport")} == {
                "routingStrategy": strategy,
                "upstreamStreamTransport": "websocket",
            }
        return api_key

    async def turn(self, transport: Transport, api_key: str) -> dict:
        payload = {
            "model": _MODEL,
            "input": "Reply with OK.",
            "instructions": "Reply briefly.",
            "prompt_cache_key": "native-backoff-thread",
            "store": False,
        }
        headers = {"Authorization": f"Bearer {api_key}", "User-Agent": "codex_cli_rs/0.153.4"}
        url = f"{self.url}{_NATIVE_ROUTE}"
        if transport == "websocket":
            async with asyncio.timeout(16), self.client.ws_connect(url, headers=headers) as ws:
                await ws.send_json({"type": "response.create", **payload})
                async for message in ws:
                    assert message.type == WSMsgType.TEXT
                    body = json.loads(message.data)
                    if body["type"] in _TERMINAL_EVENTS:
                        return body
            raise AssertionError("Native WebSocket closed without a terminal event")
        async with self.client.post(url, json={**payload, "stream": True}, headers=headers) as response:
            if response.content_type != "text/event-stream":
                return await response.json()
            terminal = [
                event
                for event in _extract_events((await response.text()).splitlines())
                if event["type"] in _TERMINAL_EVENTS
            ]
            assert len(terminal) == 1, terminal
            return terminal[0]

    async def enter_backoff(self) -> float:
        balancer = get_proxy_service_for_app(self.app)._load_balancer
        async with SessionLocal() as session:
            account = await session.get(Account, _ACTIVE)
            assert account is not None
        await balancer.record_error_backoff(account)
        runtime = balancer._runtime[_ACTIVE]
        assert runtime.error_count == 3 and runtime.last_error_at is not None
        return runtime.last_error_at + 30

    def shorten_fixture_backoff(self) -> float:
        runtime = get_proxy_service_for_app(self.app)._load_balancer._runtime[_ACTIVE]
        # Move the synthetic error observation. The production waits and
        # upstream arrival timestamps still run against the wall clock.
        runtime.last_error_at = time.time() + 1.0 - 30
        return runtime.last_error_at + 30


@pytest.fixture
async def native_proxy(app_instance: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[NativeProxy]:
    encryptor = TokenEncryptor()
    async with SessionLocal() as session:
        session.add_all(
            Account(
                id=account_id,
                chatgpt_account_id=account_id,
                email=f"{account_id}@example.invalid",
                plan_type="plus",
                access_token_encrypted=encryptor.encrypt("fixture-access"),
                refresh_token_encrypted=encryptor.encrypt("fixture-refresh"),
                id_token_encrypted=encryptor.encrypt("fixture-id"),
                last_refresh=utcnow(),
                status=status,
            )
            for account_id, status in ((_ACTIVE, AccountStatus.ACTIVE), (_PAUSED, AccountStatus.PAUSED))
        )
        await session.commit()

    turns: list[UpstreamTurn] = []

    async def upstream_responses(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            assert message.type == WSMsgType.TEXT
            payload = json.loads(message.data)
            turns.append(UpstreamTurn(request.headers.get("chatgpt-account-id"), payload["model"], time.time()))
            response_id = f"resp_{uuid4().hex}"
            await ws.send_json(
                {
                    "type": "response.created",
                    "response": {"id": response_id, "object": "response", "status": "in_progress"},
                }
            )
            await ws.send_str(_success_sse_event(response_id).removeprefix("data: ").strip())
        return ws

    mock = web.Application()
    mock.router.add_get(_NATIVE_ROUTE, upstream_responses)
    runner = web.AppRunner(mock, handler_cancellation=True)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    monkeypatch.setenv("CODEX_LB_UPSTREAM_BASE_URL", f"http://127.0.0.1:{port}/backend-api")
    monkeypatch.setenv("CODEX_LB_UPSTREAM_WEBSOCKET_TRUST_ENV", "false")
    monkeypatch.setenv("CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED", "false")
    monkeypatch.setenv("CODEX_LB_DASHBOARD_BOOTSTRAP_TOKEN", "native-backoff-fixture-bootstrap")
    get_settings.cache_clear()
    server = uvicorn.Server(uvicorn.Config(app_instance, host="127.0.0.1", port=0, log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise AssertionError("Proxy stopped before startup")
                await asyncio.sleep(0.01)
        get_proxy_service_for_app(app_instance)
        port = server.servers[0].sockets[0].getsockname()[1]
        async with ClientSession(timeout=ClientTimeout(total=16), trust_env=False) as client:
            yield NativeProxy(f"http://127.0.0.1:{port}", app_instance, client, turns)
    finally:
        server.should_exit = True
        try:
            async with asyncio.timeout(15):
                await task
        finally:
            await runner.cleanup()
            get_settings.cache_clear()


@pytest.mark.parametrize("strategy", ["capacity_weighted", "relative_availability"])
@pytest.mark.parametrize("transport", ["post", "websocket"])
async def test_native_ordinary_backoff_reports_deadline_and_recovers(
    native_proxy: NativeProxy, transport: Transport, strategy: str
) -> None:
    api_key = await native_proxy.configure(strategy)
    deadline = await native_proxy.enter_backoff()
    blocked = await native_proxy.turn(transport, api_key)
    error = blocked.get("response", blocked)["error"]
    assert error["code"] == "transient_backoff", blocked
    if transport == "post":
        assert blocked["type"] == "response.failed", blocked
    assert error["resets_at"] == math.ceil(deadline), blocked
    assert native_proxy.upstream_turns == []
    assert get_status()["level"] == "normal"

    retry_deadline = native_proxy.shorten_fixture_backoff()
    recovered = await native_proxy.turn(transport, api_key)
    assert recovered["type"] == "response.completed", recovered
    (turn,) = native_proxy.upstream_turns
    assert turn.received_at >= retry_deadline
    assert turn.account == _ACTIVE
    assert turn.model == _MODEL
    async with SessionLocal() as session:
        paused = await session.get(Account, _PAUSED)
    assert paused is not None and paused.status == AccountStatus.PAUSED
    assert get_status()["level"] == "normal"
