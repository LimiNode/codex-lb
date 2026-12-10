The release tag object is `2b357879d5bbdf25a7a200d61c70432d755bed72`, while
`v1.25.0-beta.9^{commit}` resolves to
`69f128afcbc616d9f8e924ca6583f7031d75cf82`. The previous Draft PR was based on
`e1edb761`, which is 116 commits ahead and includes later migrations and
toolchain updates. This change is intentionally release-based.

The ordinary-pool failure is distinct from hard-owner continuity. A paused
account is filtered in `_selectable_accounts`, so the canonical selector sees
only the active account and cannot infer a hard-blocked sibling. The new
`transient_backoff` result exposes the nearest deadline and avoids the generic
degraded-mode transition. Existing backoff filtering remains authoritative.

The three overload observations in the production trace are reproduced in
tests through `LoadBalancer.record_error_backoff`, not by setting only a
selector fixture counter. The tests use a mock repository and controlled
runtime state. No production container or volume is touched.

The R4 control admitted hard-continuity requests during backoff. Each failed
request could move the deadline used by ordinary traffic. A 300-second
interval cap applied from the last recorded failure allows the deadline to move
again when another failure arrives. The recovery policy keeps ownership and
availability independent so requests arriving during the hold contribute no
new attempts. Failures from work already in flight can still update health.

For example, a continuation pinned to the sole active account waits on the
same `resets_at` as a fresh turn. When the request budget expires first, its
transient error retains the retry deadline for the next turn. If the owner
becomes paused while a request waits, selection rechecks that persisted status
before admitting any turn.
