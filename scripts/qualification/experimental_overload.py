"""Run an executable overload-recovery qualification against one Codex-LB image.

The harness deliberately exercises the production ``LoadBalancer`` from the
image under test.  It uses synthetic in-memory repositories and a virtual
clock, so no database, credential, or real OpenAI endpoint is involved.  The
mock upstream is a real aiohttp server and every transport request is made
over a local socket.  Run this file once in the beta.9 image and once in the
candidate image, then compare the resulting JSON documents.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from aiohttp import ClientSession, WSMsgType, web

# Docker runs this mounted file from ``/app`` while Python sets ``sys.path[0]``
# to the read-only mount directory. Keep the image's application package
# importable without installing the qualification harness into the image.
sys.path.insert(0, os.getcwd())

import app.core.balancer.logic as balancer_logic
import app.modules.proxy.load_balancer as load_balancer_module
from app.core.clock import Clock
from app.db.models import Account, AccountStatus
from app.modules.proxy.account_cache import AccountSelectionCache
from app.modules.proxy.load_balancer import AccountConcurrencyCaps, LoadBalancer
from app.modules.proxy.repo_bundle import ProxyRepositories

try:
    from app.core.balancer.logic import _transient_backoff_deadline
except ImportError:
    # beta.9 predates the candidate helper. This fallback is only used to
    # advance the experiment clock to the known release backoff boundary.
    def _transient_backoff_deadline(state: Any) -> float | None:
        if state.error_count < 3 or state.last_error_at is None:
            return None
        return state.last_error_at + min(300, 30 * (2 ** (state.error_count - 3)))


@dataclass
class VirtualClock(Clock):
    value: float = 1_000.0

    def monotonic(self) -> float:
        return self.value

    def time(self) -> float:
        return self.value

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.value, UTC)

    def advance(self, seconds: float) -> None:
        self.value += seconds


class AccountsRepository:
    def __init__(self, accounts: list[Account]) -> None:
        self.accounts = accounts

    async def list_accounts(self) -> list[Account]:
        return list(self.accounts)

    async def update_status_if_current(
        self,
        account_id: str,
        status: AccountStatus,
        deactivation_reason: str | None = None,
        reset_at: int | None = None,
        *,
        blocked_at: int | None = None,
        **_expected: Any,
    ) -> bool:
        account = next((candidate for candidate in self.accounts if candidate.id == account_id), None)
        if account is None:
            return False
        account.status = status
        account.deactivation_reason = deactivation_reason
        account.reset_at = reset_at
        account.blocked_at = blocked_at
        return True

    async def update_status(
        self,
        account_id: str,
        status: AccountStatus,
        deactivation_reason: str | None = None,
        reset_at: int | None = None,
        *,
        blocked_at: int | None = None,
    ) -> None:
        await self.update_status_if_current(
            account_id,
            status,
            deactivation_reason,
            reset_at,
            blocked_at=blocked_at,
        )


class UsageRepository:
    async def latest_by_account(
        self,
        window: str | None = None,
        *,
        account_ids: Collection[str] | None = None,
    ) -> dict[str, Any]:
        del window, account_ids
        return {}


class StickyRepository:
    async def get_account_id(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs
        return None

    async def get_account_id_and_abandonment(self, *args: Any, **kwargs: Any) -> SimpleNamespace:
        del args, kwargs
        return SimpleNamespace(account_id=None, continuity_abandoned=False)


@asynccontextmanager
async def repositories(
    accounts: AccountsRepository,
    usage: UsageRepository,
    sticky: StickyRepository,
) -> AsyncIterator[ProxyRepositories]:
    yield ProxyRepositories(
        accounts=cast(Any, accounts),
        usage=cast(Any, usage),
        request_logs=cast(Any, object()),
        sticky_sessions=cast(Any, sticky),
        api_keys=cast(Any, object()),
        additional_usage=cast(Any, object()),
    )


@dataclass
class MockUpstream:
    clock: VirtualClock
    overloaded: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    _runner: web.AppRunner | None = None
    _site: web.TCPSite | None = None
    base_url: str = ""

    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/responses", self.responses)
        app.router.add_get("/sse", self.sse)
        app.router.add_get("/ws", self.websocket)
        app.router.add_post("/delay", self.delay)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await self._site.start()
        sockets = self._site._server.sockets if self._site._server is not None else []
        if not sockets:
            raise RuntimeError("mock upstream did not expose a listening socket")
        self.base_url = f"http://127.0.0.1:{sockets[0].getsockname()[1]}"

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    def _record(self, kind: str) -> None:
        self.events.append(
            {
                "kind": kind,
                "virtual_time": self.clock.time(),
                "wall_time": time.perf_counter(),
                "overloaded": self.overloaded,
            }
        )

    async def responses(self, request: web.Request) -> web.Response:
        del request
        self._record("http")
        if self.overloaded:
            return web.json_response({"error": {"code": "server_is_overloaded"}}, status=503)
        return web.json_response({"id": "mock-response", "status": "completed"})

    async def sse(self, request: web.Request) -> web.StreamResponse:
        self._record("sse")
        response = web.StreamResponse(
            status=503 if self.overloaded else 200,
            headers={"Content-Type": "text/event-stream"},
        )
        await response.prepare(request)
        if self.overloaded:
            await response.write(b'data: {"error":"server_is_overloaded"}\n\n')
        else:
            await response.write(b'data: {"type":"response.completed"}\n\n')
        await response.write_eof()
        return response

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        self._record("websocket")
        websocket = web.WebSocketResponse()
        await websocket.prepare(request)
        if self.overloaded:
            await websocket.close(code=1013, message=b"try again later")
        else:
            await websocket.send_str('{"type":"response.completed"}')
            await websocket.close()
        return websocket

    async def delay(self, request: web.Request) -> web.Response:
        del request
        self._record("cancelled_candidate")
        await asyncio.sleep(30)
        return web.json_response({"status": "completed"})


def _percentile(samples: list[float], percentile: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, int((len(ordered) * percentile + 0.999999))))
    return ordered[index]


def _account(account_id: str, status: AccountStatus) -> Account:
    return Account(
        id=account_id,
        chatgpt_account_id=f"workspace-{account_id}",
        email=f"{account_id}@example.invalid",
        plan_type="plus",
        access_token_encrypted=b"synthetic-access-token",
        refresh_token_encrypted=b"synthetic-refresh-token",
        id_token_encrypted=b"synthetic-id-token",
        last_refresh=datetime.fromtimestamp(0, UTC),
        status=status,
        deactivation_reason=None,
        security_work_authorized=False,
    )


@dataclass
class Harness:
    clock: VirtualClock
    upstream: MockUpstream
    balancer: LoadBalancer
    active: Account
    paused: Account
    degraded_transitions: list[str]

    async def seed_backoff(self) -> float:
        for _ in range(3):
            await self.balancer.record_error_backoff(self.active)
        runtime = self.balancer._runtime[self.active.id]
        deadline = _transient_backoff_deadline(
            SimpleNamespace(error_count=runtime.error_count, last_error_at=runtime.last_error_at)
        )
        if deadline is None:
            raise AssertionError("record_error_backoff did not create a deadline")
        return deadline

    async def select(self, *, hard_owner: bool = False, with_lease: bool = False) -> Any:
        options: dict[str, Any] = {
            "routing_strategy": "usage_weighted",
            "required_account_id": self.active.id if hard_owner else None,
            "required_account_is_ownership_constraint": hard_owner,
            "required_continuity_owner": hard_owner,
        }
        if with_lease:
            options.update(
                lease_kind="stream",
                estimated_lease_tokens=1.0,
                concurrency_caps=AccountConcurrencyCaps(response_create_limit=0, stream_limit=128),
            )
        return await self.balancer.select_account(**options)


def _make_harness() -> Harness:
    clock = VirtualClock()
    upstream = MockUpstream(clock)
    active = _account("active", AccountStatus.ACTIVE)
    paused = _account("paused", AccountStatus.PAUSED)
    accounts = AccountsRepository([paused, active])
    usage = UsageRepository()
    sticky = StickyRepository()
    degraded: list[str] = []

    # ``select_account`` has a default real-clock read in nested strategy
    # helpers. Redirect that one module-level read to the same virtual clock so
    # every production selector decision observes the experiment's timeline.
    balancer_logic.time.time = clock.time
    load_balancer_module.get_settings = lambda: SimpleNamespace(circuit_breaker_enabled=False)  # type: ignore[assignment]
    load_balancer_module.set_degraded = degraded.append  # type: ignore[assignment]

    load_balancer_module.set_normal = lambda: None  # type: ignore[assignment]
    balancer = LoadBalancer(
        lambda: repositories(accounts, usage, sticky),
        clock=clock,
    )
    balancer._selection_inputs_cache = AccountSelectionCache(ttl_seconds=0)
    return Harness(clock, upstream, balancer, active, paused, degraded)


async def _send_http(session: ClientSession, harness: Harness) -> int:
    async with session.post(f"{harness.upstream.base_url}/responses") as response:
        await response.read()
        return response.status


async def _ordinary_profile(harness: Harness, clients: int) -> dict[str, Any]:
    deadline = await harness.seed_backoff()
    caps = {"clients": clients, "deadline": deadline}
    started_at = harness.clock.time()
    wall_started_at = time.perf_counter()
    selection_attempts = 0
    transient_errors = 0
    no_account_errors = 0
    successful_requests = 0
    failed_requests = 0
    recovery_latencies: list[float] = []
    async with ClientSession() as session:
        wait_until: float | None = None
        for _round_number in range(120):

            async def attempt() -> None:
                nonlocal selection_attempts, transient_errors, no_account_errors, wait_until
                selection = await harness.select()
                selection_attempts += 1
                if selection.account is None:
                    if selection.error_code == "transient_backoff":
                        transient_errors += 1
                        if selection.resets_at is not None:
                            wait_until = float(selection.resets_at)
                    if selection.error_message and "No available accounts" in selection.error_message:
                        no_account_errors += 1
                    return
                await harness.balancer.release_account_lease(selection.lease)

            await asyncio.gather(*(attempt() for _ in range(clients)))
            if wait_until is not None:
                harness.clock.value = wait_until
                break
            harness.clock.advance(1.0)

        harness.clock.value = deadline - 0.001
        early = await harness.select()
        early_unavailable = early.account is None
        await harness.balancer.release_account_lease(early.lease)

        harness.clock.value = deadline

        async def recovery_attempt() -> None:
            nonlocal successful_requests, failed_requests, selection_attempts
            selection = await harness.select()
            selection_attempts += 1
            if selection.account is None:
                failed_requests += 1
                return
            status = await _send_http(session, harness)
            if status == 200:
                successful_requests += 1
                recovery_latencies.append(harness.clock.time() - started_at)
                await harness.balancer.record_success(selection.account)
            else:
                failed_requests += 1
            await harness.balancer.release_account_lease(selection.lease)

        await asyncio.gather(*(recovery_attempt() for _ in range(clients)))

        boundary = await harness.select()
        boundary_available = boundary.account is not None
        await harness.balancer.release_account_lease(boundary.lease)

    return {
        **caps,
        "selection_attempts": selection_attempts,
        "transient_backoff_errors": transient_errors,
        "generic_no_account_errors": no_account_errors,
        "upstream_attempts": sum(event["kind"] == "http" for event in harness.upstream.events),
        "successful_requests": successful_requests,
        "failed_requests": failed_requests,
        "recovery_latency_p50_seconds": _percentile(recovery_latencies, 0.50),
        "recovery_latency_p95_seconds": _percentile(recovery_latencies, 0.95),
        "recovery_latency_p99_seconds": _percentile(recovery_latencies, 0.99),
        "wall_elapsed_seconds": round(time.perf_counter() - wall_started_at, 6),
        "upstream_attempts_per_virtual_second": round(
            sum(event["kind"] == "http" for event in harness.upstream.events) / max(1.0, deadline - started_at),
            6,
        ),
        "retry_budget_supported": False,
        "retry_budget_exhausted": None,
        "peak_concurrent_leases": 0,
        "early_deadline_unavailable": early_unavailable,
        "at_deadline_available": boundary_available,
        "paused_status_preserved": harness.paused.status == AccountStatus.PAUSED,
        "degraded_transitions": len(harness.degraded_transitions),
    }


async def _hard_owner_scenario(harness: Harness) -> dict[str, Any]:
    deadline_before = await harness.seed_backoff()
    harness.upstream.overloaded = True
    hard_owner_attempts = 0
    failed_requests = 0
    deadlines: list[float] = [deadline_before]
    start_time = harness.clock.time()
    peak_concurrent_leases = 0
    async with ClientSession() as session:
        for second in range(8):
            harness.clock.value = start_time + second

            async def hard_attempt() -> None:
                nonlocal hard_owner_attempts, failed_requests
                selection = await harness.select(hard_owner=True, with_lease=True)
                if selection.account is None:
                    failed_requests += 1
                    return
                hard_owner_attempts += 1
                nonlocal peak_concurrent_leases
                pressure = await harness.balancer.account_pressure_snapshot(harness.active.id)
                peak_concurrent_leases = max(peak_concurrent_leases, pressure[1])
                status = await _send_http(session, harness)
                if status >= 500:
                    await harness.balancer.record_error_backoff(selection.account)
                await harness.balancer.release_account_lease(selection.lease)

            await asyncio.gather(*(hard_attempt() for _ in range(4)))
            runtime = harness.balancer._runtime[harness.active.id]
            current_deadline = _transient_backoff_deadline(
                SimpleNamespace(error_count=runtime.error_count, last_error_at=runtime.last_error_at)
            )
            if current_deadline is not None and current_deadline > deadlines[-1]:
                deadlines.append(current_deadline)

        harness.upstream.overloaded = False
        final_deadline = deadlines[-1]
        harness.clock.value = final_deadline
        recovery = await harness.select()
        recovered = recovery.account is not None
        await harness.balancer.release_account_lease(recovery.lease)

    return {
        "hard_owner_attempts": hard_owner_attempts,
        "hard_owner_failed_requests": failed_requests,
        "hard_owner_attempts_per_virtual_second": round(hard_owner_attempts / 8.0, 6),
        "hard_owner_peak_concurrent_leases": peak_concurrent_leases,
        "deadline_initial": deadline_before,
        "deadline_final": deadlines[-1],
        "deadline_extensions": max(0, len(deadlines) - 1),
        "deadline_extension_seconds": deadlines[-1] - deadline_before,
        "ordinary_recovery_at_final_deadline": recovered,
        "retry_budget_supported": False,
        "retry_budget_exhausted": None,
        "upstream_attempts": sum(event["kind"] == "http" for event in harness.upstream.events),
        "degraded_transitions": len(harness.degraded_transitions),
    }


async def _transport_and_cancellation(harness: Harness) -> dict[str, Any]:
    harness.upstream.overloaded = False
    deadline = await harness.seed_backoff()
    harness.clock.value = deadline
    statuses: dict[str, int] = {}
    async with ClientSession() as session:
        selection = await harness.select(with_lease=True, hard_owner=True)
        if selection.account is None:
            raise AssertionError("transport scenario could not select the recovered account")
        async with session.get(f"{harness.upstream.base_url}/sse") as response:
            await response.read()
            statuses["sse"] = response.status
        await harness.balancer.release_account_lease(selection.lease)

        selection = await harness.select(with_lease=True, hard_owner=True)
        if selection.account is None:
            raise AssertionError("websocket scenario could not select the recovered account")
        async with session.ws_connect(f"{harness.upstream.base_url}/ws") as websocket:
            message = await websocket.receive()
            statuses["websocket"] = 200 if message.type == WSMsgType.TEXT else 500
        await harness.balancer.release_account_lease(selection.lease)

        selection = await harness.select(with_lease=True, hard_owner=True)
        if selection.account is None:
            raise AssertionError("cancellation scenario could not select the recovered account")
        request = asyncio.create_task(session.post(f"{harness.upstream.base_url}/delay"))
        await asyncio.sleep(0)
        request.cancel()
        try:
            await request
        except asyncio.CancelledError:
            pass
        await harness.balancer.release_account_lease(selection.lease)
        pressure = await harness.balancer.account_pressure_snapshot(harness.active.id)

    return {
        "transport_statuses": statuses,
        "leases_after_cancellation": pressure[1],
        "cancellation_released_lease": pressure[1] == 0,
    }


async def run(variant: str, clients: list[int]) -> dict[str, Any]:
    all_events: list[dict[str, Any]] = []
    profiles: list[dict[str, Any]] = []
    for client_count in clients:
        profile_harness = _make_harness()
        await profile_harness.upstream.start()
        try:
            profile = await _ordinary_profile(profile_harness, client_count)
            profiles.append(profile)
        finally:
            await profile_harness.upstream.close()
    hard_harness = _make_harness()
    await hard_harness.upstream.start()
    try:
        hard_owner = await _hard_owner_scenario(hard_harness)
        all_events.extend(hard_harness.upstream.events)
    finally:
        await hard_harness.upstream.close()
    transport_harness = _make_harness()
    await transport_harness.upstream.start()
    try:
        transport = await _transport_and_cancellation(transport_harness)
        all_events.extend(transport_harness.upstream.events)
    finally:
        await transport_harness.upstream.close()
    return {
        "variant": variant,
        "scenario": "executable_load_balancer_with_local_mock_upstream",
        "upstream": "aiohttp HTTP 503/200, SSE, WebSocket, and cancellation endpoints",
        "profiles": profiles,
        "hard_owner": hard_owner,
        "transport": transport,
        "mock_upstream_events": all_events,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", required=True, choices=("baseline", "candidate"))
    parser.add_argument("--clients", default="1,4,8,16,32")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    clients = [int(value) for value in args.clients.split(",") if value]
    if not clients or any(value < 1 for value in clients):
        raise SystemExit("--clients must contain positive integers")
    result = asyncio.run(run(args.variant, clients))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"variant": args.variant, "profiles": len(result["profiles"])}, sort_keys=True))


if __name__ == "__main__":
    main()
