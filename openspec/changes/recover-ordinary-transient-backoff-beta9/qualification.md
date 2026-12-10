# R5 overload recovery

The [R6 warm-path audit](warm-path-audit.md) extends the C results below.
The [standalone B branch](https://github.com/LimiNode/codex-lb/tree/fix/beta9-overload-ordinary-only)
records the native POST/SSE correction and qualification of `ln.5-ordinary`.

The [OpenSpec account-routing change](specs/account-routing/spec.md)
defines the routing contract. For a fresh selection, C keeps the required
owner and returns `transient_backoff` with `resets_at` while that owner is
backed off. The request budget governs waiting. The account becomes eligible
at the deadline and still passes the normal admission checks. The patch uses
the existing transport budget and introduces no new scheduler or setting.

## Images

| Variant | Source revision | Local tag |
| --- | --- | --- |
| A · upstream beta.9 | `69f128afcbc616d9f8e924ca6583f7031d75cf82` | `ghcr.io/soju06/codex-lb:1.25.0-beta.9` |
| B · ordinary correction | `2c9f9b3ae45c32236c78cf70146416fa06bd857f` | `liminode/codex-lb:1.25.0-beta.9-ln.4-ordinary` |
| C · ordinary correction and hard-owner deadline propagation | `a41e7600f5ad9c1aaca1129cc265aa6316ecadf6` | `liminode/codex-lb:1.25.0-beta.9-ln.4` |
| R4 · research control | `e9154248159270d33acc3f7fc7d9c3666149be1a` | `liminode/codex-lb:1.25.0-beta.9-ln.3` |

B is independently reproducible from the release using the
[ordinary-only source patch](../../../docs/liminode/r5-ordinary-only.patch.gz).
The standalone ref is `fix/beta9-overload-ordinary-only`. B and C have full OCI
revision labels. Docker's local descriptor, image ID, RepoDigests, OS and
labels are available in [image inspect](../../../docs/liminode/r5-qualification/image-inspect.json).
B and C are local builds. The recorded descriptors are local OCI index
descriptors. The [source checks](../../../docs/liminode/r5-qualification/source-hashes.log) matched
four changed Python files to Git checkouts.

## Component experiment

Each image ran the same executable harness twice in Linux Docker. The
ordinary scenario starts with one active account and one paused account.
The test driver polls generic selection failures once per virtual second
and uses `resets_at` when supplied. Separate boundary probes check the
fractional deadline and are excluded from the load-profile counters.

| Clients | A selections | B / C / R4 selections each | A entries into degraded | B / C / R4 entries into degraded | Upstream requests per image |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 121 | 2 | 120 | 0 | 1 |
| 4 | 484 | 8 | 480 | 0 | 4 |
| 8 | 968 | 16 | 960 | 0 | 8 |
| 16 | 1936 | 32 | 1920 | 0 | 16 |
| 32 | 3872 | 64 | 3840 | 0 | 32 |

All ordinary profiles recovered at 120 virtual seconds. The archives store
virtual recovery percentiles and measured socket duration separately. In
this scenario the improvement is in calls to the selector.

| Variant | Hard-owner selection failures | Actual upstream 503s during backoff | Peak leases during hard-owner load | Added virtual seconds |
| --- | ---: | ---: | ---: | ---: |
| A | 32 | 0 | 0 | 0 |
| B | 32 | 0 | 0 | 0 |
| C | 32 | 0 | 0 | 0 |
| R4 | 0 | 32 | 4 | 187 |

The mixed component scenario submitted four owner requests per virtual
second over eight seconds. B and C reported a typed deadline for the
explicitly required account and recovered on that account. The R4 owner
errors moved the deadline from 120 to 307 virtual seconds after the start.
The 300-second backoff interval is measured from the latest error, so it
sets no bound on total recovery time across subsequent failures.

Each cap profile held concurrent work at limits 1, 2 and 4 while 32
selections competed. The observed peaks were 1, 2 and 4 with 31, 30 and 28
denials and zero final leases. Component cancellation confirms arrival at
the mock and the mock handler's cancellation. The harness owns its component
lease cleanup.

Raw events and counts for both repeats are under
[r5-qualification](../../../docs/liminode/r5-qualification/). The
[R4 report](../../../docs/liminode/overload-recovery-experimental.md) describes the historical
experiment with the original counters.

## Production routes

The official beta.9 image returned `no_accounts` and entered degraded
mode on HTTP, SSE and WebSocket in the negative control. C returned the
typed deadline on all three routes when the backoff exceeded the request
budget. When the deadline fit the budget, each transport waited and
dispatched on the active account. The same routes preserved ownership in
mixed continuation and ordinary traffic. The route suite also exercised
soft sticky and Single account routing.

The Linux tests ran with the original application files from the images.
[A](../../../docs/liminode/r5-qualification/linux-routes-A-image-negative.log)
failed all three assertions for the expected reason.
[B](../../../docs/liminode/r5-qualification/linux-routes-B.log) passed 14 cases.
[C](../../../docs/liminode/r5-qualification/linux-routes-C.log) passed 18 cases.

The sustained-503 test issued eight mixed client requests. In the recorded
run, four 503 attempts reached the mock, including one continuation. After
the responses formed transient backoff, requests with and without the
continuation ID carried the same deadline and sent zero additional upstream
requests in the hold. The test shortened the remaining hold after observing
the original deadline and verified recovery on the same live app and account.
The 429 test sent two rejected attempts and then succeeded on the pinned
account. The measured intervals were 2.032 and 2.036 seconds, both above the
two-second `Retry-After`.
[Upstream events](../../../docs/liminode/r5-qualification/linux-routes-C-upstream.xml)

The cap tests held real upstream turns while 32 distinct competing requests
each received a cap denial. The held leases and upstream arrivals stayed
at 1, 2 and 4 for their respective scenarios. The cancellation test waited
for an upstream arrival, cancelled the downstream request and observed the
production stream lease drain from one to zero. A subsequent request
completed through the same instance.

The scoped Linux checks passed [413 routing tests](../../../docs/liminode/r5-qualification/linux-routing-unit.log),
[66 existing retry regressions](../../../docs/liminode/r5-qualification/linux-transport-regressions.log)
and [115 fixture checks](../../../docs/liminode/r5-qualification/linux-fixtures.log).
An initial [broader backend run](../../../docs/liminode/r5-qualification/linux-unit-interrupted.log.gz)
was interrupted after fixture and environment errors. Mounting the full source
tree cleared the fixture collection errors in the 115-test rerun. Full-suite
Linux and GitHub-hosted CI results remain unavailable.

The hard-owner contract applies to a new selection, including the owner
validation paths that re-enter it. The WebSocket scenarios connect a fresh
downstream socket per turn. In the warm WebSocket negative control, the
mock sent `response.created` and `response.completed` for the first turn.
A continuation on the same open socket reached the upstream about six
seconds before the owner's deadline and completed in all three images.
The early arrivals were 5.996 seconds (A), 5.994 seconds (B) and
5.995 seconds (C). A mock that skipped
`response.created` instead stalled at response-create admission and hid
the early dispatch. The warm WebSocket path therefore retains the beta.9
behavior and fails the broader hard-owner recovery requirement. Warm
bridge reuse remains unqualified. C stays on **HOLD**
for production rollout. B is **READY FOR CONTROLLED CANARY** on the strength
of its Linux route results and the verified SQLite rollback. Its scope is the
ordinary fix. The verdict does not cover a rollout beyond the canary, and
the hosted and full-suite CI gaps remain.
[Warm-socket fixture patch](../../../docs/liminode/r5-qualification/warm-websocket-negative-control.patch.gz)
· [A](../../../docs/liminode/r5-qualification/linux-routes-A-warm-control.log)
· [B](../../../docs/liminode/r5-qualification/linux-routes-B-warm-control.log)
· [C](../../../docs/liminode/r5-qualification/linux-routes-C-warm-negative.log)

## Linux reproduction

To rebuild B, check out `fix/beta9-overload-ordinary-only` at the revision
listed above and run from its clean worktree.

```bash
revision=$(git rev-parse HEAD)
docker build -t liminode/codex-lb:1.25.0-beta.9-ln.4-ordinary \
  --build-arg VCS_REF="$revision" --build-arg OCI_VERSION=1.25.0-beta.9-ln.4-ordinary \
  --build-arg OCI_SOURCE=https://github.com/LimiNode/codex-lb .
```

Use the [component harness](../../../scripts/qualification/experimental_overload.py)
with one of the four images and its matching variant label.

```bash
mkdir -p results
docker run --rm --pull never --network none --cpus=1 --memory=256m \
  -v "$PWD/scripts/qualification:/qualification:ro" -v "$PWD/results:/results" \
  -w /app --entrypoint python liminode/codex-lb:1.25.0-beta.9-ln.4 \
  /qualification/experimental_overload.py --variant C --output /results/component-C-1.json.gz
```

The [route tests](../../../tests/integration/test_overload_recovery_policy.py)
use loopback Uvicorn, production proxy requests and a local aiohttp upstream.
Each test runs with synthetic credentials and a separate SQLite fixture.
The test layer below retains the application files from the chosen image.

```bash
docker build -f scripts/qualification/Dockerfile.tests \
  --build-arg RUNTIME=liminode/codex-lb:1.25.0-beta.9-ln.4 -t codex-lb-r5-tests .
docker run --rm --pull never --network none -v "$PWD/tests:/app/tests:ro" \
  -v "$PWD/pyproject.toml:/app/pyproject.toml:ro" --entrypoint python codex-lb-r5-tests \
  -m pytest -q -p no:cacheprovider --timeout=45 tests/integration/test_overload_recovery_policy.py
```

For A, build the test layer on the official image and run with
`-k longer_than_budget` to reproduce the three expected failures. For B,
use the ordinary image and run with
`-k 'not mixed_ordinary_and_continuation and not sustained_http_503'`.
To reproduce the warm-socket negative control, apply the compressed fixture
patch in a disposable checkout of this PR, then run the same container
command with the mounted tests and
`tests/integration/test_overload_warm_control.py` as the pytest target.
All three images are expected to fail the deadline assertion.

## Rollback and GitHub Actions

A seeded one isolated SQLite database per candidate. B and C each ran the
upgrade path, then A ran it again on the same state. At every step the
Alembic head was `20260913_000000_add_oidc_provider_flow`. Both synthetic
accounts and their encrypted credentials, dashboard settings and the
sticky ownership binding survived. The [rollback log](../../../docs/liminode/r5-qualification/rollback.log)
and [fixture script](../../../scripts/qualification/rollback_state.py) record
the checks.

```bash
mkdir -p rollback-fixture
run_state() {
  docker run --rm --pull never --network none -e PYTHONPATH=/app \
    -v "$PWD/scripts/qualification:/qualification:ro" \
    -v "$PWD/rollback-fixture:/qualification-state" --entrypoint python "$1" \
    /qualification/rollback_state.py "$2"
}
run_state ghcr.io/soju06/codex-lb:1.25.0-beta.9 seed
run_state liminode/codex-lb:1.25.0-beta.9-ln.4-ordinary verify
run_state ghcr.io/soju06/codex-lb:1.25.0-beta.9 verify
```

Use a new empty fixture directory for the separate C run.

Repository Actions permissions report `enabled: true`, the file
`.github/workflows/ci.yml` exists on `main`, and the Actions page shows no
registered workflows or runs. The authenticated API lists zero workflows
and returns 404 for the CI workflow, including on an attempt to enable
`ci.yml` by name. An owner with an activation banner can
enable workflows in the Actions tab. If the owner sees the same empty
workflow list with permissions enabled, GitHub Support can investigate
workflow registration. CI already declares pull request triggers. The
release workflows reviewed for this check trigger on separate events,
including main pushes, release publication, or a merged beta release PR
targeting main. No Actions settings were changed.
