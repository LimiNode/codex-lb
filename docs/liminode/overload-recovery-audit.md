# Overload recovery audit — release-based corrective pass

## Identity

The audited release is `v1.25.0-beta.9^{commit}` at
`69f128afcbc616d9f8e924ca6583f7031d75cf82`. The tag object is
`2b357879d5bbdf25a7a200d61c70432d755bed72`. The previous Draft PR baseline
`e1edb7612a6752ed065e5330eb5496d54decb8c5` is 116 commits newer and is not used
for this corrective release branch.

The beta.9 migration head is `20260913_000000_add_oidc_provider_flow`. The
newer PR #1 baseline contains later SCIM/subscription-overflow migrations, so
its image and rollback path are not interchangeable with this release branch.

The normative requirements are in
[recover-ordinary-transient-backoff-beta9](../../openspec/changes/recover-ordinary-transient-backoff-beta9/).

## Findings

The hard-owner patch from PR #2486 remains useful and is carried separately.
The ordinary production path had a different failure. `_selectable_accounts`
removed paused accounts before selection. With one active account in transient
backoff, the selector saw one backoff candidate, no hard-blocked sibling, and
returned generic `No available accounts`. The load balancer then entered
degraded mode for an ordinary request.

## Corrective behavior

The canonical selector now returns `transient_backoff` with the nearest local
deadline when exactly one ordinary candidate is in active transient backoff.
It does not admit that account early, reset counters, remove pauses, or bypass
quota and credential gates. Existing bounded transport recovery parses the
retry hint and performs a later selection after the deadline. The deadline is
also preserved in the external error envelope.

## Regression evidence

Selector tests cover the exact deadline and preserve the hard-owner exception.
LoadBalancer contract tests form the state by calling
`record_error_backoff` three times, reproduce the ordinary single-active plus
paused topology, verify that degraded mode is not entered, and then advance the
runtime timestamp beyond the deadline to prove recovery without restart.

The release-based branch has focused tests passing. HTTP/SSE/WebSocket
integration subsets pass locally, and the deterministic concurrency artifact is
available below. Linux hosted CI and real upstream load profiles remain
unavailable, so the result stays at `HOLD — ADDITIONAL EVIDENCE REQUIRED`.

R2 adds the real two-account topology regression with one `PAUSED` and one
`ACTIVE` account, forms the active account's state through repeated
`record_error_backoff` calls, verifies no degraded transition, and checks
recovery after the resulting 120-second deadline. Boundary tests cover
fractional timestamps and the 300-second cap. A hard-owner stream-cap control
proves the ownership exception does not bypass local concurrency admission.
Transport integration qualification on this checkout passes 46 transient-retry
streaming tests, 11 WebSocket retry/overload tests, and 9 HTTP bridge
retry/overload tests. The deterministic mock-upstream concurrency artifact is
stored in [overload-recovery-qualification.json](overload-recovery-qualification.json).
It models one active plus one paused account and a 30-second recovery. With
deadline-aware retry, amplification is 2 attempts per client across 1/4/8/16/32
clients. The generic beta.9 no-deadline model polls once per second and reaches
31 attempts per client. This is a qualification model, not a hosted load test
or evidence from real upstream traffic.

The final release-based image build succeeded as
`liminode/codex-lb:1.25.0-beta.9-ln.3` from HEAD `e9154248`. Its local image
ID is `sha256:949a28c9278a05c33bc884cf87fd5063d072dcecd40989066b7d11ead3857f56`.
Docker reports the same value as the local `RepoDigest`; no registry manifest
exists because this image was not pushed. OCI labels identify revision
`e9154248`, version `1.25.0-beta.9-ln.3`, and source
`https://github.com/LimiNode/codex-lb/tree/e9154248`. The SHA-256 of
`/app/app/core/balancer/logic.py` inside the image matches the checkout at
`8c2c332d74cd7fedece93b9051d2c1db3622696030030eb82723aac08f4316d1`.
The image smoke test passed the fractional-deadline assertion.

The running official beta.9 image is available locally as
`ghcr.io/soju06/codex-lb:1.25.0-beta.9`, with image ID and manifest digest
`sha256:093344377e618acab906a36a4ed23d23e4b2f0fd2882e38df545b170d4278832`.
Its revision label is the release commit and its source hash is
`8bf6db97c8bbd35e385cb957e7e45229a50411756b0d4a8ebaf6d3a1bfca4d53`.
The Docker Hub alias could not be pulled, but the locally cached GHCR image
provides the published release artifact for this comparison. An isolated
SQLite state was upgraded with the official image, passed through the
candidate image, and opened again with the official image. The Alembic head
remained `20260913_000000_add_oidc_provider_flow`, and seeded account and
sticky-session rows survived both transitions. This is an image and migration
compatibility check, not a production rollback.

GitHub Actions reports zero registered workflows for the fork, so no hosted
workflow run can be started from this repository. This is recorded as an
external qualification blocker rather than represented as a passing CI result.

## R4 experimental qualification

The arithmetic profile is retained as an `analytical_reference_model`. R4 also
adds an executable comparison that runs the production `LoadBalancer` from the
official beta.9 and candidate images against the same local aiohttp mock
upstream. The raw baseline and candidate JSON, commands, image inspect output,
and measured tables are in
[overload-recovery-experimental.md](overload-recovery-experimental.md).

The experiment reproduces the beta.9 ordinary defect. Across 1/4/8/16/32
clients, baseline selection attempts are 121/484/968/1936/3872 with generic
errors and degraded transitions. Candidate attempts are 2/8/16/32/64 with
typed transient-backoff errors and no degraded transitions. Both recover at the
120-second virtual deadline and send one successful local HTTP request per
client.

The hard-owner scenario observes 32 candidate owner requests over eight virtual
seconds, a peak of four concurrent leases, and a deadline extension from 120 to
307 seconds after repeated 503 responses. Ordinary recovery succeeds at the
final deadline. This bounded extension is evidence for an outstanding retry
coordination risk, not a basis for silently changing ownership policy.

The harness exercises the production LoadBalancer and local transport sockets.
It does not start the full FastAPI proxy route, authentication stack, or a
transport retry budget. Hosted Linux CI and full proxy-route qualification
remain pending, so the status stays `HOLD — ADDITIONAL EVIDENCE REQUIRED`.
