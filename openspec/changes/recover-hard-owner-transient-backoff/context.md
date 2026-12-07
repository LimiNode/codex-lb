The baseline is the local fork HEAD `e1edb7612a6752ed065e5330eb5496d54decb8c5`.
The upstream tag `v1.25.0-beta.9` is `2b357879d5bbdf25a7a200d61c70432d755bed72`.
The targeted upstream fix is commit `004e46eb` from PR #2486, with follow-up
selection-path commits `427fb19c`, `6951b3c6`, and `60a1512a`. They are
transferred as a focused adaptation rather than merging upstream `main`.

The fallback remains bounded by the existing error backoff calculation. It is
used only after status, re-authentication, quota, cooldown, and other hard
eligibility checks, and only for a proven hard continuity owner. A caller's
ordinary `required_account_id`, preference, or configured single-account route
does not establish ownership. A paused, deactivated, rate-limited,
quota-exceeded, or expired-credential owner is still rejected.

The incident evidence available locally reports repeated
`server_is_overloaded`, overload isolation, and subsequent `No available
accounts` responses with `excluded_count=0`. Runtime logs and the production
database are read-only evidence sources. No production container, volume, or
account state is changed by this change.
