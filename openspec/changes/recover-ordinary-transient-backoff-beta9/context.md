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
