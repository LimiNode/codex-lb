# Overload recovery audit

## Scope and baseline

The audited baseline is fork commit `e1edb7612a6752ed065e5330eb5496d54decb8c5`.
The requested production reference is upstream `v1.25.0-beta.9`, commit
`2b357879d5bbdf25a7a200d61c70432d755bed72`. The local fork currently tracks
`origin/main` at the baseline commit. No production image, database, or running
container was modified during this audit.

The normative change record is [recover-hard-owner-transient-backoff](../../openspec/changes/recover-hard-owner-transient-backoff/),
with the account-routing delta in its `specs/account-routing/spec.md`.

## Incident evidence

The supplied 7 December 2026 UTC log sequence records repeated
`server_is_overloaded` errors, overload isolation, and then `No available
accounts` with `excluded_count=0`. An account is selected again shortly after
the degraded response. This is consistent with a local selection rejection
rather than proof that every upstream account is permanently unavailable.

The local code and tests show that transient error backoff is account-scoped and
bounded. Overload isolation is a separate runtime penalty. Paused,
deactivated, quota, credential, model, and concurrency restrictions remain hard
eligibility gates.

## Root cause

`select_account` removes active accounts inside transient error backoff from
`available` and records them in `in_error_backoff`. Its fallback requires more
than one backed-off account or a hard-blocked sibling. Hard continuity selection
narrows the pool to the resolved owner before calling the selector, so neither
condition can be true for a single owner. The request therefore fails closed as
`hard_affinity_saturated` or `continuity_owner_unavailable`, even when the owner
is only locally backed off.

The same narrowing occurs in hard-sticky, bridge/required-owner, pinned-owner,
and unbound paths. Soft sticky routing is intentionally unchanged.

## Runtime evidence

Read-only inspection of the running `codex-lb` container confirms image
`ghcr.io/soju06/codex-lb:1.25.0-beta.9`, two configured accounts, one `active`
and one `paused`, and no database writes. Over the last seven days the
request-log database contains approximately 1.3k `server_is_overloaded` failures
and 344 `no_accounts` failures in the rolling seven-day window (read at
13:58 UTC). The overload count changes as the window advances. Around 09:29 UTC
on 7 December, five consecutive
`no_accounts` failures occurred for `prompt_cache` requests with
`sticky_key_source=thread_header` after repeated overloads on the same active
account. The paused account was not used. This evidence supports the
single-active-account hard-owner failure mode, while upstream availability
remains an independent external factor.

The supplied trace adds a tighter sequence at 07:59 UTC. Three overloads on
the active account are followed by isolation at 07:59:57, a degraded response
at 07:59:58, and repeated `No available accounts` until a later selection
returns to the same account. That sequence is the regression scenario used by
the deterministic selector tests.

## Upstream comparison

PR #2486 commit `004e46eb` introduces the explicit `hard_owner_pool` flag and
adds focused unit tests. Follow-ups `427fb19c`, `6951b3c6`, and `60a1512a`
complete propagation through bridge, pinned-owner, and unbound paths. PR #2627
(`18c60ccf`) adds HTTP integration coverage and carries the same selection fix.
The local patch adapts the minimal selection changes and does not merge the
unrelated upstream branch history.

## Change and safety boundary

The fix reuses the existing backoff expiry calculation and nearest-recovery
candidate selection. It does not reset counters, remove manual pauses, ignore
quota or credentials, replay a request, change the requested model, or permit
cross-account migration of hard continuity state. A truly unavailable owner
still returns a typed selection failure.

## Verification plan and current status

Focused regressions cover the active sole-owner case, hard persisted
unavailability, healthy-sibling preference, pinned-owner retention, and the
required-owner contract path. The three touched test modules pass 414 tests.
Ruff, formatting, proxy architecture, cancellation-safety, and timing-seam
checks pass. Targeted `ty` checks pass for all touched Python modules. Full
`ty check` remains a pre-existing Windows/platform failure in unrelated scripts
and tests (`uvloop`, `fcntl`, `os.fork`, `os.killpg`). The change validates with
OpenSpec strict change validation. Full repository spec validation still reports
existing long-requirement warnings. Hosted CI and a production Docker
deployment are outside this local workspace and remain pending review.

The requested full unit/simulation command is not green on this Windows host.
The initial collection attempt failed because four unrelated test modules use
the host `cp1251` default against UTF-8 JSON or Unix-only `uvloop`/`fcntl`.
After excluding those platform-only collection failures, 1,846 tests passed
and one unrelated timing-sensitive startup-probe test failed at its 100 ms
Windows deadline. The focused 414-test selection suite is unaffected.

The isolated image build succeeded as
`liminode/codex-lb:1.25.0-beta.9-limi.1` with digest
`sha256:68d1aabe0a24a54ebedad9f9e757cd00d41b657d98c856a440c8d82256ea7b3d`.
An isolated container smoke test admitted an active sole hard owner in bounded
backoff. The running production container was not restarted or replaced.

## Build, test, and rollback

Use the repository's existing `uv` commands and Dockerfile in an isolated test
environment. Keep the current image tag and database volume unchanged during
development. Rollback is a container image tag change back to the baseline
image, with no migration or data restoration required by this patch.
