"""Run an executable overload-recovery qualification against one Codex-LB image.

The harness deliberately exercises the production ``LoadBalancer`` from the
image under test.  It uses synthetic in-memory repositories and a virtual
clock, so no database, credential, or real OpenAI endpoint is involved.  The
mock upstream is a real aiohttp server and every transport request is made
over a local socket. Run the same script in each image with `--network none`.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import logging
import math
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
from unittest.mock import patch

from aiohttp import ClientSession, WSMsgType, web
from cryptography.fernet import Fernet

# Docker runs this mounted file from ``/app`` while Python sets ``sys.path[0]``
# to the read-only mount directory. Keep the image's application package
# importable without installing the qualification harness into the image.
sys.path.insert(0, os.getcwd())

import app.core.balancer.logic as balancer_logic
import app.modules.proxy.load_balancer as load_balancer_module
from app.core.balancer.logic import ERROR_BACKOFF_THRESHOLD, AccountState
from app.core.clock import Clock
from app.core.crypto import TokenEncryptor
from app.core.resilience import degradation
from app.db.models import Account, AccountStatus
from app.modules.proxy.account_cache import AccountSelectionCache
from app.modules.proxy.load_balancer import AccountConcurrencyCaps, AccountSelection, LoadBalancer
from app.modules.proxy.repo_bundle import ProxyRepositories

try:
    from app.core.balancer.logic import _transient_backoff_deadline
except ImportError:
    # beta.9 predates the candidate helper. This fallback is only used to
    # advance the experiment clock to the known release backoff boundary.
    def _transient_backoff_deadline(state: AccountState) -> float | None:
        if state.error_count < ERROR_BACKOFF_THRESHOLD or state.last_error_at is None:
            return None
        return state.last_error_at + min(300, 30 * (2 ** (state.error_count - ERROR_BACKOFF_THRESHOLD)))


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
    started_at: float = field(default_factory=time.perf_counter)
    delayed_request_arrived: asyncio.Event = field(default_factory=asyncio.Event)
    _runner: web.AppRunner | None = None
    base_url: str = ""

    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/responses", self.responses)
        app.router.add_get("/sse", self.sse)
        app.router.add_get("/ws", self.websocket)
        app.router.add_post("/delay", self.delay)
        self._runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.base_url = f"http://127.0.0.1:{self._runner.addresses[0][1]}"

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    def record(self, kind: str, **fields: Any) -> None:
        self.events.append(
            {
                "kind": kind,
                "virtual_time": self.clock.time(),
                "wall_seconds": time.perf_counter() - self.started_at,
                **fields,
            }
        )

    def _record_arrival(self, request: web.Request, transport: str, status: int | None) -> None:
        self.record(
            "upstream_arrival",
            phase=request.headers["X-Qualification-Phase"],
            client=int(request.headers["X-Qualification-Client"]),
            transport=transport,
            status=status,
        )

    async def responses(self, request: web.Request) -> web.Response:
        status = 503 if self.overloaded else 200
        self._record_arrival(request, "http", status)
        if self.overloaded:
            return web.json_response({"error": {"code": "server_is_overloaded"}}, status=status)
        return web.json_response({"id": "mock-response", "status": "completed"})

    async def sse(self, request: web.Request) -> web.Response:
        self._record_arrival(request, "sse", 200)
        return web.Response(
            text='data: {"type":"response.completed"}\n\n',
            content_type="text/event-stream",
        )

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        self._record_arrival(request, "websocket", 101)
        websocket = web.WebSocketResponse()
        await websocket.prepare(request)
        await websocket.send_str('{"type":"response.completed"}')
        await websocket.close()
        return websocket

    async def delay(self, request: web.Request) -> web.Response:
        self._record_arrival(request, "delayed_http", None)
        self.delayed_request_arrived.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.record("mock_handler_cancelled", phase="cancellation")
            raise
        raise AssertionError("unreleased cancellation barrier")


def _latency_percentiles(samples: list[float]) -> dict[str, float | None]:
    ordered = sorted(samples)
    return {
        label: ordered[math.ceil(quantile * len(ordered)) - 1] if ordered else None
        for label, quantile in (("p50", 0.50), ("p95", 0.95), ("p99", 0.99))
    }


def _headers(phase: str, client: int) -> dict[str, str]:
    return {"X-Qualification-Phase": phase, "X-Qualification-Client": str(client)}


def _account(account_id: str, status: AccountStatus, encryptor: TokenEncryptor) -> Account:
    return Account(
        id=account_id,
        chatgpt_account_id=f"workspace-{account_id}",
        email=f"{account_id}@example.invalid",
        plan_type="plus",
        access_token_encrypted=encryptor.encrypt("synthetic-access-token"),
        refresh_token_encrypted=encryptor.encrypt("synthetic-refresh-token"),
        id_token_encrypted=encryptor.encrypt("synthetic-id-token"),
        last_refresh=datetime.fromtimestamp(0, UTC),
        status=status,
        deactivation_reason=None,
        security_work_authorized=False,
    )


@dataclass
class Harness:
    upstream: MockUpstream
    balancer: LoadBalancer
    active: Account
    paused: Account
    observed_account_tier: int = 0

    @property
    def clock(self) -> VirtualClock:
        return self.upstream.clock

    async def seed_backoff(self) -> float:
        for _ in range(3):
            await self.balancer.record_error_backoff(self.active)
        expected_deadline = self.clock.time() + 120.0
        assert self.deadline() == expected_deadline
        self.upstream.record("backoff_seeded", deadline=expected_deadline, errors=3)
        return expected_deadline

    def deadline(self) -> float | None:
        runtime = self.balancer._runtime[self.active.id]
        return _transient_backoff_deadline(
            AccountState(
                account_id=self.active.id,
                status=self.active.status,
                error_count=runtime.error_count,
                last_error_at=runtime.last_error_at,
            )
        )

    async def select(
        self,
        phase: str,
        client: int,
        *,
        hard_owner: bool = False,
        stream_limit: int,
    ) -> AccountSelection:
        selection = await self.balancer.select_account(
            routing_strategy="usage_weighted",
            required_account_id=self.active.id if hard_owner else None,
            required_account_is_ownership_constraint=hard_owner,
            required_continuity_owner=hard_owner,
            lease_kind="stream",
            estimated_lease_tokens=1.0,
            concurrency_caps=AccountConcurrencyCaps(response_create_limit=0, stream_limit=stream_limit),
        )
        _, leases, _ = await self.balancer.account_pressure_snapshot(self.active.id)
        runtime = self.balancer._runtime.get(self.active.id)
        if runtime is not None and runtime.health_tier != self.observed_account_tier:
            self.upstream.record(
                "account_health_tier_transition",
                before=self.observed_account_tier,
                after=runtime.health_tier,
            )
            self.observed_account_tier = runtime.health_tier
        self.upstream.record(
            "selection",
            phase=phase,
            client=client,
            hard_owner=hard_owner,
            account_id=selection.account.id if selection.account is not None else None,
            error_code=selection.error_code,
            error_message=selection.error_message,
            resets_at=selection.resets_at,
            stream_leases=leases,
        )
        return selection


@asynccontextmanager
async def _scenario(*, clock_start: float = 1_000.0) -> AsyncIterator[Harness]:
    clock = VirtualClock(clock_start)
    upstream = MockUpstream(clock)
    encryptor = TokenEncryptor(key=Fernet.generate_key())
    active = _account("active", AccountStatus.ACTIVE, encryptor)
    paused = _account("paused", AccountStatus.PAUSED, encryptor)
    accounts = AccountsRepository([paused, active])
    usage = UsageRepository()
    sticky = StickyRepository()
    balancer = LoadBalancer(lambda: repositories(accounts, usage, sticky), encryptor=encryptor, clock=clock)
    balancer._selection_inputs_cache = AccountSelectionCache(ttl_seconds=0)

    def set_degraded(reason: str | None = None) -> None:
        upstream.record("set_degraded_call", reason=reason)
        before = degradation.get_status()["level"]
        degradation.set_degraded(reason)
        after = degradation.get_status()["level"]
        if before != after:
            upstream.record("degradation_transition", before=before, after=after)

    def set_normal() -> None:
        before = degradation.get_status()["level"]
        degradation.set_normal()
        after = degradation.get_status()["level"]
        if before != after:
            upstream.record("degradation_transition", before=before, after=after)

    degradation.set_normal()
    await upstream.start()
    try:
        # Some nested strategy calls read logic.time.time() directly. Keep
        # their timeline consistent without changing the process-wide clock.
        with (
            patch.object(balancer_logic, "time", SimpleNamespace(time=clock.time)),
            patch.object(load_balancer_module, "set_degraded", set_degraded),
            patch.object(load_balancer_module, "set_normal", set_normal),
        ):
            yield Harness(upstream, balancer, active, paused)
    finally:
        await upstream.close()
        degradation.set_normal()


async def _send_http(
    session: ClientSession,
    harness: Harness,
    selection: AccountSelection,
    phase: str,
    client: int,
) -> None:
    account = selection.account
    if account is None:
        return
    try:
        async with session.post(f"{harness.upstream.base_url}/responses", headers=_headers(phase, client)) as response:
            await response.read()
            harness.upstream.record("client_response", phase=phase, client=client, status=response.status)
            if response.status >= 500:
                await harness.balancer.record_error_backoff(account)
            elif response.status == 200:
                await harness.balancer.record_success(account)
    finally:
        await harness.balancer.release_account_lease(selection.lease)


def _metrics(events: list[dict[str, Any]], *, phase: str | None = None) -> dict[str, Any]:
    per_request = [event for event in events if phase is None or event.get("phase") == phase]
    selections = [event for event in per_request if event["kind"] == "selection"]
    selection_failures = [event for event in selections if event["account_id"] is None]
    arrivals = [event for event in per_request if event["kind"] == "upstream_arrival"]
    arrival_buckets: dict[int, int] = {}
    for arrival in arrivals:
        second = math.floor(arrival["wall_seconds"])
        arrival_buckets[second] = arrival_buckets.get(second, 0) + 1
    return {
        "selection_attempts": len(selections),
        "selection_failures": len(selection_failures),
        "selection_failure_codes": {
            code: sum((event["error_code"] or "untyped") == code for event in selection_failures)
            for code in sorted({event["error_code"] or "untyped" for event in selection_failures})
        },
        "generic_no_account_errors": sum(
            "No available accounts" in (event["error_message"] or "") for event in selection_failures
        ),
        "upstream_attempts": len(arrivals),
        "upstream_failures": sum(event["status"] is not None and event["status"] >= 400 for event in arrivals),
        "successful_responses": sum(
            event["kind"] == "client_response" and 200 <= event["status"] < 300 for event in per_request
        ),
        "cancellations": sum(event["kind"] == "client_cancelled" for event in per_request),
        "upstream_attempts_per_wall_second_bucket": arrival_buckets,
        "peak_concurrent_stream_leases": max((event["stream_leases"] for event in selections), default=0),
    }


async def _result(harness: Harness) -> dict[str, Any]:
    events = harness.upstream.events
    _, remaining_leases, _ = await harness.balancer.account_pressure_snapshot(harness.active.id)
    return {
        "metrics": {
            **_metrics(events),
            "set_degraded_calls": sum(event["kind"] == "set_degraded_call" for event in events),
            "degradation_transitions": sum(event["kind"] == "degradation_transition" for event in events),
            "transitions_to_degraded": sum(
                event["kind"] == "degradation_transition" and event["after"] == "degraded" for event in events
            ),
            "observed_account_health_tier_transitions": sum(
                event["kind"] == "account_health_tier_transition" for event in events
            ),
            "final_global_health": degradation.get_status()["level"],
            "remaining_stream_leases": remaining_leases,
        },
        "paused_status_preserved": harness.paused.status == AccountStatus.PAUSED,
        "events": events,
    }


async def _ordinary_profile(clients: int) -> dict[str, Any]:
    async with _scenario() as harness, ClientSession() as session:
        deadline = await harness.seed_backoff()
        started_at = harness.clock.time()
        wall_started_at = time.perf_counter() - harness.upstream.started_at
        pending = {client: started_at for client in range(clients)}

        async def attempt(client: int) -> None:
            selection = await harness.select("ordinary", client, stream_limit=clients)
            if selection.account is not None:
                del pending[client]
                await _send_http(session, harness, selection, "ordinary", client)
            else:
                pending[client] = max(harness.clock.time() + 1.0, selection.resets_at or 0)

        while pending:
            next_attempt_at = min(pending.values())
            if next_attempt_at > deadline + 2.0:
                break
            harness.clock.value = next_attempt_at
            due = [client for client, at in pending.items() if at == next_attempt_at]
            await asyncio.gather(*(attempt(client) for client in due))

        successes = [
            event for event in harness.upstream.events if event["kind"] == "client_response" and event["status"] == 200
        ]
        return {
            "clients": clients,
            "deadline": deadline,
            "unrecovered_clients": sorted(pending),
            "recovery_latency_virtual_seconds": _latency_percentiles(
                [event["virtual_time"] - started_at for event in successes]
            ),
            "recovery_latency_wall_seconds": _latency_percentiles(
                [event["wall_seconds"] - wall_started_at for event in successes]
            ),
            **await _result(harness),
        }


async def _boundary_profile(*, hard_owner: bool) -> dict[str, Any]:
    async with _scenario(clock_start=1_000.25) as harness:
        deadline = await harness.seed_backoff()
        for phase, now in (("before_deadline", deadline - 0.001), ("at_deadline", deadline)):
            harness.clock.value = now
            selection = await harness.select(phase, 0, hard_owner=hard_owner, stream_limit=1)
            await harness.balancer.release_account_lease(selection.lease)
        return {"hard_owner": hard_owner, "deadline": deadline, **await _result(harness)}


async def _mixed_overload_profile(clients: int = 4, rounds: int = 8) -> dict[str, Any]:
    async with _scenario() as harness, ClientSession() as session:
        deadline_before = await harness.seed_backoff()
        harness.upstream.overloaded = True
        deadlines = [deadline_before]
        start = harness.clock.time()

        async def attempt(phase: str, client: int, *, hard_owner: bool) -> None:
            selection = await harness.select(phase, client, hard_owner=hard_owner, stream_limit=clients)
            await _send_http(session, harness, selection, phase, client)

        for second in range(rounds):
            harness.clock.value = start + second
            await asyncio.gather(
                *(attempt("hard_owner_overload", client, hard_owner=True) for client in range(clients))
            )
            await attempt("ordinary_during_overload", clients, hard_owner=False)
            deadline = harness.deadline()
            if deadline is not None and deadline > deadlines[-1]:
                deadlines.append(deadline)
                harness.upstream.record("backoff_deadline_extended", deadline=deadline)
        harness.upstream.overloaded = False
        for phase, now in (("initial_deadline", deadline_before), ("current_deadline", deadlines[-1])):
            harness.clock.value = now
            await attempt(phase, clients, hard_owner=False)
            await attempt(phase, 0, hard_owner=True)
        return {
            "owner_requests_during_overload": clients * rounds,
            "stream_limit": clients,
            "deadline_initial": deadline_before,
            "deadline_final": deadlines[-1],
            "deadline_extensions": len(deadlines) - 1,
            "deadline_extension_seconds": deadlines[-1] - deadline_before,
            "owner_during_overload": _metrics(harness.upstream.events, phase="hard_owner_overload"),
            "ordinary_during_overload": _metrics(harness.upstream.events, phase="ordinary_during_overload"),
            **await _result(harness),
        }


async def _cap_profile(stream_limit: int, clients: int = 32) -> dict[str, Any]:
    async with _scenario() as harness, ClientSession() as session:
        # Hold all granted leases until the whole batch has attempted
        # production admission so the configured cap is necessarily tested.
        selections = await asyncio.gather(
            *(harness.select("cap", client, hard_owner=True, stream_limit=stream_limit) for client in range(clients))
        )
        await asyncio.gather(
            *(_send_http(session, harness, selection, "cap", client) for client, selection in enumerate(selections))
        )
        return {"clients": clients, "stream_limit": stream_limit, **await _result(harness)}


async def _socket_checks() -> dict[str, Any]:
    async with _scenario() as harness, ClientSession() as session:
        deadline = await harness.seed_backoff()
        harness.clock.value = deadline
        async with session.get(f"{harness.upstream.base_url}/sse", headers=_headers("sse", 0)) as response:
            assert response.status == 200 and "response.completed" in await response.text()
            harness.upstream.record("client_response", phase="sse", client=0, status=response.status)
        async with session.ws_connect(f"{harness.upstream.base_url}/ws", headers=_headers("websocket", 0)) as websocket:
            message = await websocket.receive()
            assert message.type == WSMsgType.TEXT and json.loads(message.data)["type"] == "response.completed"
            harness.upstream.record("client_response", phase="websocket", client=0, status=200)
        selection = await harness.select("cancellation", 0, hard_owner=True, stream_limit=1)
        assert selection.lease is not None

        async def request() -> None:
            async with session.post(
                f"{harness.upstream.base_url}/delay", headers=_headers("cancellation", 0)
            ) as response:
                await response.read()

        task = asyncio.create_task(request())
        try:
            await asyncio.wait_for(harness.upstream.delayed_request_arrived.wait(), timeout=5.0)
            task.cancel()
            (outcome,) = await asyncio.gather(task, return_exceptions=True)
            assert isinstance(outcome, asyncio.CancelledError)
            harness.upstream.record("client_cancelled", phase="cancellation", client=0)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await harness.balancer.release_account_lease(selection.lease)
        return {
            "mock_arrival_confirmed_before_cancel": harness.upstream.delayed_request_arrived.is_set(),
            "lease_cleanup_owner": "component_harness",
            **await _result(harness),
        }


async def run(variant: str, clients: list[int]) -> dict[str, Any]:
    return {
        "variant": variant,
        "scope": "production_load_balancer_component",
        "client_retry_policy": "Use resets_at when present, otherwise poll every virtual second",
        "transport_retry_budget_tested": False,
        "production_cancellation_cleanup_tested": False,
        "ordinary_profiles": [await _ordinary_profile(count) for count in clients],
        "boundary_profiles": [await _boundary_profile(hard_owner=owner) for owner in (False, True)],
        "mixed_overload": await _mixed_overload_profile(),
        "cap_profiles": [await _cap_profile(cap) for cap in (1, 2, 4)],
        "loopback_socket_checks": await _socket_checks(),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", required=True, choices=("A", "B", "C", "R4", "baseline", "candidate"))
    parser.add_argument("--clients", default="1,4,8,16,32")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    clients = [int(value) for value in args.clients.split(",") if value]
    if not clients or any(value < 1 for value in clients):
        parser.error("--clients must contain positive integers")
    # Keep one structured event for each observation in the output, rather
    # than printing thousands of repeated selector warning lines to stdout.
    logging.basicConfig(level=logging.ERROR)
    variant = {"baseline": "A", "candidate": "R4"}.get(args.variant, args.variant)
    result = asyncio.run(run(variant, clients))
    payload = json.dumps(result, separators=(",", ":")) + "\n"
    if args.output.suffix == ".gz":
        args.output.write_bytes(gzip.compress(payload.encode(), mtime=0))
    else:
        args.output.write_text(payload, encoding="utf-8")
    print(json.dumps({"variant": variant, "profiles": len(result["ordinary_profiles"])}))


if __name__ == "__main__":
    main()
