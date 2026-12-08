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

The release-based branch has focused tests passing. Linux hosted CI,
HTTP/SSE/WebSocket integration qualification, concurrency load profiles, and a
release-based Docker rollback check remain pending and keep the result at
`HOLD — ADDITIONAL EVIDENCE REQUIRED`.

R2 adds the real two-account topology regression with one `PAUSED` and one
`ACTIVE` account, forms the active account's state through repeated
`record_error_backoff` calls, verifies no degraded transition, and checks
recovery after the resulting 120-second deadline. Boundary tests cover
fractional timestamps and the 300-second cap. A hard-owner stream-cap control
proves the ownership exception does not bypass local concurrency admission.
The focused selector/transport suite currently passes 44 tests.

Transport integration qualification on this checkout passes 46 transient-retry
streaming tests, 11 WebSocket retry/overload tests, and 9 HTTP bridge
retry/overload tests. The deterministic mock-upstream concurrency artifact is
stored in [overload-recovery-qualification.json](overload-recovery-qualification.json).
It models one active plus one paused account and a 30-second recovery. With
deadline-aware retry, amplification is 2 attempts per client across 1/4/8/16/32
clients. The generic beta.9 no-deadline model polls once per second and reaches
31 attempts per client. This is a qualification model, not a hosted load test
or evidence from real upstream traffic.

The release-based image build succeeded as
`liminode/codex-lb:1.25.0-beta.9-limi.2` with image digest
`sha256:c864c8d420f831998e46c74fe5b956c62ee327acd79222c0a714f8446d58dc0f`.
The image smoke test passed the ordinary-backoff deadline assertion. The
upstream `soju06/codex-lb:1.25.0-beta.9` image was not present locally, so an
image-level rollback comparison remains pending.
