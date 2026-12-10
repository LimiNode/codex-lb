# R6 ordinary recovery qualification

The [R7 cap diagnosis](cap-diagnosis.md) follows contenders to a terminal
outcome on both beta.9 and ln.5. The [R7 operational snapshot](canary-preflight.md)
records the current launch configuration and request baseline.

## Runtime identity

| Runtime | OCI revision | Local image ID |
| --- | --- | --- |
| `ghcr.io/soju06/codex-lb:1.25.0-beta.9` | `69f128afcbc616d9f8e924ca6583f7031d75cf82` | `sha256:093344377e618acab906a36a4ed23d23e4b2f0fd2882e38df545b170d4278832` |
| `liminode/codex-lb:1.25.0-beta.9-ln.4-ordinary` | `2c9f9b3ae45c32236c78cf70146416fa06bd857f` | `sha256:ba6a49f58df1da5b41ca124e7ee38836ff0902786ca6a7e7776b215e47c9544c` |
| `liminode/codex-lb:1.25.0-beta.9-ln.5-ordinary` | `c2202103fe70efaa1f4d6f13daffae4fc4b3f67c` | `sha256:4e3081a0be2da7361aecd7149450d826c51ff9d1d67717ab97ba31f05ae724df` |

Docker reports an OCI index for each local ID. The ln.5 `linux/amd64`
manifest digest is `sha256:e91bd72c975afe8cdda479ac406d4ebfac4508969c08f94966ea117450c1f2af`.
The ln.5 build used a clean detached checkout. All five Python files
changed from beta.9 matched the checkout hashes when read from the new
image. Git `app` tree is `5ead31800fee41fbde2e1e5b741b9b06787cca5d`.
[Image metadata and source hashes](evidence/image-source-ln5.log)

## Native Codex route

Read-only inspection of access logs confirmed HTTP POST and WebSocket on
`/backend-api/codex/responses`. An aggregate of 100 recent `gpt-6.2-sol`
requests showed 75 WebSocket downstream and 25 HTTP downstream, both with
WebSocket upstream. The stored routing strategy was
`relative_availability`. The test also covers `capacity_weighted`, which
the audit listed. It uses sticky routing, one active account and one
paused account, API-key authorization, WebSocket upstream, smart HTTP
downstream transport policy, HTTP bridge disabled, response-create limit
8, stream limit 32 and stream recovery reserve 1.

Loopback Uvicorn used the image's FastAPI app and a local mock upstream
with synthetic credentials and a separate SQLite fixture per test. The
test establishes runtime backoff through the load balancer, sends an
ordinary request with a 10-second budget during a 30-second hold, and
checks the exact epoch deadline, zero upstream dispatches and normal
proxy health. It then moves the synthetic backoff observation timestamp
to exercise real-clock waiting and checks upstream arrival at or after
the resulting deadline, with the original active account and model.
The paused account stays paused. Each downstream WebSocket is fresh.

| Candidate | Native route result |
| --- | --- |
| beta.9 | 4 expected failures. POST and WebSocket exposed `no_accounts` and logged degraded mode. [Pytest output](evidence/native-A.log.gz) |
| ln.4 ordinary | 2 expected failures in POST and 2 WebSocket passes. The SSE terminal retained `transient_backoff` and dropped `resets_at`. [Pytest output](evidence/native-ln4.log.gz) |
| ln.5 ordinary | 4 passes. Both transports preserved the deadline, avoided degradation and recovered after the hold. [Pytest output](evidence/native-ln5.log) |

The sole runtime diff from ln.4 ordinary passes the parsed retry deadline
to the existing `response.failed` builder when an HTTP error arrives after
the SSE stream has started. Selection, persisted status, ownership and
admission limits follow the ordinary branch's existing code paths.

## Routing safeguards

The same 13 existing cases passed on the official beta.9 runtime and on
ln.5. They exercise recorded previous-response ownership and same-owner
WebSocket reuse, native sticky binding and cap spillover without rebinding,
upstream `Retry-After`, paused and disabled statuses, persisted rate-limit
admission and quota state after restart. [beta.9 output](evidence/guards-A.log)
[ln.5 output](evidence/guards-ln5.log)

The Responses API contract and transient retry suites passed 132 cases on
the exact ln.5 runtime. [Pytest output](evidence/transport-ln5.log)

The R5 production-route fixture also ran on ln.5. Eleven ordinary routing
and cancellation cases passed. All three stream-cap cases timed out at one
CPU while waiting for 32 distinct contenders to register cap denials in
the 12-second observation window. The fixture had already reached the
configured cap and logged cap refusals. Both beta.9 and ln.4 reproduced the
same timeout at one CPU. Ln.5 also reproduced it at two and four CPUs. The
complete 32-contender check did not pass in R6. R5 recorded a pass on ln.4.
[ln.5 route suite at one CPU](evidence/routes-ln5-one-cpu.log.gz)
[beta.9 caps at one CPU](evidence/caps-A-one-cpu.log.gz)
[ln.4 caps at one CPU](evidence/caps-ln4-one-cpu.log.gz)
[ln.5 caps at two CPUs](evidence/caps-ln5-two-cpu.log.gz)
[ln.5 caps at four CPUs](evidence/caps-ln5-four-cpu.log.gz)
[R5 ln.4 route run](https://github.com/LimiNode/codex-lb/blob/373bd62cb324d118bd9ff191ed73eeb52d6ad554/docs/liminode/r5-qualification/linux-routes-B.log)

A diagnostic run added counters only at the fixture timeout. Both beta.9
and ln.5 had exactly 1, 2 and 4 upstream turns and the same number of live
leases at their respective limits. No competing request completed or
returned a final selection denial to the fixture within 12 seconds. The
cap refusal logs were emitted by attempts inside sticky selection.
[Diagnostic output](evidence/cap-timeout-counters.log)

## Reproduction

The production Dockerfile builds the runtime from the revision above. The
test layer adds the checkout's frozen development dependencies. The Linux
test containers mount the tests and Pytest configuration read-only and use
`--network none`. Application code runs from the image.

```bash
revision=c2202103fe70efaa1f4d6f13daffae4fc4b3f67c
version=1.25.0-beta.9-ln.5-ordinary
runtime=liminode/codex-lb:$version
git worktree add --detach /tmp/codex-lb-r6-runtime "$revision"
docker build --build-arg VCS_REF="$revision" --build-arg OCI_VERSION="$version" \
  --build-arg OCI_SOURCE=https://github.com/LimiNode/codex-lb -t "$runtime" \
  /tmp/codex-lb-r6-runtime

test_dir=$(mktemp -d)
cp pyproject.toml uv.lock "$test_dir"
cat > "$test_dir/Dockerfile" <<'DOCKERFILE'
ARG RUNTIME
FROM ghcr.io/astral-sh/uv:0.12.12 AS uv-bin
FROM ${RUNTIME} AS test-dependencies
USER root
COPY --from=uv-bin /uv /usr/local/bin/uv
WORKDIR /deps
COPY pyproject.toml uv.lock ./
ENV UV_PROJECT_ENVIRONMENT=/opt/test-venv UV_LINK_MODE=copy
RUN uv sync --frozen --no-install-project --extra metrics --extra tracing
FROM ${RUNTIME}
COPY --from=test-dependencies /opt/test-venv /opt/test-venv
ENV PATH="/opt/test-venv/bin:$PATH"
DOCKERFILE
docker build --build-arg RUNTIME="$runtime" -t codex-lb-r6-tests "$test_dir"

r6_pytest() {
  docker run --rm --pull never --network none --cpus=1 --memory=1g \
    -e PYTHONPATH=/app -v "$PWD/tests:/app/tests:ro" \
    -v "$PWD/pyproject.toml:/app/pyproject.toml:ro" \
    --entrypoint python codex-lb-r6-tests -m pytest -q -p no:cacheprovider --timeout=45 "$@"
}
r6_pytest tests/integration/test_native_ordinary_backoff.py
r6_pytest tests/unit/test_proxy_api_responses_contract.py tests/integration/test_proxy_transient_retry.py
r6_pytest \
  tests/integration/test_proxy_websocket_responses.py::test_backend_responses_websocket_preserves_recorded_previous_response_account_owner \
  tests/integration/test_proxy_websocket_responses.py::test_backend_responses_websocket_same_owner_followup_skips_selector_revalidation \
  tests/integration/test_proxy_sticky_sessions.py::test_proxy_stream_bare_session_spills_under_cap_without_rebinding \
  tests/integration/test_proxy_sticky_sessions.py::test_proxy_codex_session_id_pins_responses_and_compact_without_sticky_threads \
  tests/integration/test_proxy_transient_retry.py::test_native_codex_stream_code_less_429_exhaustion_preserves_upstream_retry_after \
  tests/unit/test_load_balancer.py::test_select_account_ignores_reset_when_disabled \
  tests/unit/test_load_balancer.py::test_select_account_reports_paused_and_deactivated_without_reauth_reason \
  tests/unit/test_load_balancer.py::test_select_account_skips_rate_limited_until_reset \
  tests/integration/test_load_balancer_integration.py::test_load_balancer_does_not_reactivate_explicit_quota_from_fresh_exhausted_secondary_usage \
  tests/unit/test_load_balancer.py::test_state_from_account_keeps_quota_exceeded_after_restart_when_persisted_blocked_at_is_recent
```

Rebuild the test layer on each historical runtime to reproduce the failures
in the table. The ln.5 tests recorded here reused `/opt/test-venv` from the
ln.4 test layer built from the same lockfile. Docker only copied that test
environment. The artifact used for a canary is the standalone runtime.

For the R5 route and cap checks, extract the fixture from its pinned source
revision. Its application imports still resolve from the Linux runtime.

```bash
git fetch origin fix/beta9-overload-recovery-release
git show 373bd62cb324d118bd9ff191ed73eeb52d6ad554:tests/integration/test_overload_recovery_policy.py \
  > "$test_dir/test_overload_recovery_policy.py"
docker run --rm --pull never --network none --cpus=1 --memory=1g \
  -e PYTHONPATH=/app -v "$PWD/tests:/app/tests:ro" \
  -v "$PWD/pyproject.toml:/app/pyproject.toml:ro" \
  -v "$test_dir/test_overload_recovery_policy.py:/tmp/test_overload_recovery_policy.py:ro" \
  --entrypoint python codex-lb-r6-tests -m pytest -c /app/pyproject.toml \
  --confcutdir=/app --noconftest -p tests.conftest -q -p no:cacheprovider --timeout=45 \
  /tmp/test_overload_recovery_policy.py -k 'not mixed_ordinary_and_continuation and not sustained_http_503'
```

Ruff lint and format checks passed for the changed Python files. Strict
OpenSpec validation passed for this change. Repository-wide non-strict
spec validation passed 65 of 65. The repository-wide strict run flagged
existing requirement-length warnings in 58 spec files.

## CI status

The repository Actions API returned `enabled: true`. The contents API
reported that `.github/workflows/ci.yml` exists on `main` with blob SHA
`94718ed1ef6062f211c935f1e3b488aba43e618d`. The Actions API listed zero
workflows and zero runs, and lookup of `ci.yml` returned HTTP 404. Hosted
CI qualification is pending workflow registration.

A broader Linux run of units and simulations used the clean ln.4 source
tree `2c9f9b3a`, a writable tar export, three xdist workers and no external
network. It reached about 7% and recorded failures before the 480-second
supervisor deadline returned exit 124. This run provides no full-suite
result. The runtime-image results above apply to the identified ln.5
candidate.

Two 85-second diagnostics without xdist used writable full Git archives of
beta.9 and ln.5 and `-vv -x` to expose individual test IDs. Both collected
10,409 tests. They passed 96 and 97 cases respectively before exit 124 in
`test_additional_usage_repo.py`. The diagnostics ended before the earlier
failure region.

## Canary scope

The regression covers new account selection and the native terminal error
boundary. Warm WebSocket reuse and warm HTTP bridge admission remain
under the beta.9 policy. The controlled canary uses the pinned local image
and observes regular workload. See the [runbook](canary.md) and
[isolated rehearsal](canary-rehearsal.log) for cutover and rollback.
