## ADDED Requirements

### Requirement: Ordinary sole-candidate transient backoff is typed

When administrative and model filtering leave one ordinary candidate and that
candidate is inside local transient error backoff, selection MUST preserve the
backoff and return `transient_backoff` with the nearest retry deadline. It MUST
NOT enter global degraded mode solely for this temporary local state.

#### Scenario: Active account reports its backoff deadline

- **GIVEN** one active account has reached transient error backoff
- **AND** other configured accounts are paused or deactivated
- **WHEN** an ordinary unbound selection runs
- **THEN** no account is admitted during the active backoff
- **AND** selection returns `transient_backoff` and `resets_at`

#### Scenario: Recovery proceeds after the deadline

- **GIVEN** an ordinary account selection previously returned `transient_backoff`
- **WHEN** the local backoff deadline has elapsed
- **THEN** the account becomes selectable through the normal selector
- **AND** no process restart is required

#### Scenario: Temporary backoff does not mark the global pool degraded

- **GIVEN** the only selectable account is temporarily in transient backoff
- **WHEN** selection returns the typed failure
- **THEN** global degraded state is not entered
- **AND** the error preserves the retry deadline for transport recovery

### Requirement: Proven hard owners may use bounded backoff fallback

When a caller has proven hard continuity ownership and the owner is the sole
candidate, selection MAY use the existing bounded backoff fallback. This
exception MUST NOT apply to ordinary account restrictions or single-account
routing and MUST preserve persisted eligibility gates.

#### Scenario: Hard owner remains available during local backoff

- **GIVEN** a proven hard continuity owner is active and in transient backoff
- **WHEN** selection runs with the hard-owner pool
- **THEN** the owner is returned without clearing its error counters

#### Scenario: Persistent hard restriction still fails closed

- **GIVEN** the proven owner is paused, deactivated, quota-exceeded, rate-limited,
  expired, out of scope, or at a local cap
- **WHEN** selection runs
- **THEN** no alternate account is selected
