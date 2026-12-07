## Why

When a request has a resolved hard continuity owner, the selection pipeline
narrowes the candidate pool to that owner before applying transient error
backoff. The existing fallback condition only admits a backed-off account when
there is another backed-off account or a hard-blocked sibling. A one-account
hard-owner pool therefore becomes empty and returns `hard_affinity_saturated`
or `continuity_owner_unavailable` even though the owner is active and only
temporarily penalized by local runtime health.

The production incident shows this failure with `server_is_overloaded` bursts
followed by `No available accounts`, while the account remains usable after a
bounded recovery interval. Persisted restrictions must continue to fail closed.

## What Changes

- Add an explicit `hard_owner_pool` selection flag for pools already narrowed
  to a resolved hard continuity owner.
- Permit the existing bounded transient-backoff fallback for that sole owner
  only when the caller carries proven ownership evidence. Ordinary account
  restrictions, preferences, and single-account routing remain subject to the
  normal backoff.
- Thread the flag through hard-sticky, bridge/required-owner, pinned-owner, and
  unbound continuity selection paths.
- Add regression tests proving recovery for an active owner, fail-closed
  behavior for paused owners, and unchanged healthy-sibling selection.
- Record the audit evidence, upstream comparison, test results, and remaining
  deployment limitations in `docs/liminode/overload-recovery-audit.md`.

## Impact

No schema, setting, quota, credential, retry-count, or deployment behavior
changes. The patch is limited to selection eligibility and preserves hard
continuity ownership. The production container and database remain untouched.
