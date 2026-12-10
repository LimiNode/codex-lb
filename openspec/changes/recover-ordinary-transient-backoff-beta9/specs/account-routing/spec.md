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

### Requirement: Proven hard owners remain bound during transient backoff

When a request enters account selection with ownership restricted to one
account and that account otherwise qualifies for admission but is inside
local transient error backoff, selection MUST return `transient_backoff`
with the owner's retry deadline. The failed selection MUST NOT dispatch
the request upstream, and ownership MUST remain bound to that account.
The transport MUST preserve the retry deadline
on a terminal transient-backoff error and MUST apply its existing request
budget to any wait before re-selection.

#### Scenario: Hard-owner requests wait on the same account

- **GIVEN** a proven hard continuity owner is active and in transient backoff
- **WHEN** a request selects its required owner before the retry deadline
- **THEN** selection returns `transient_backoff` and `resets_at`
- **AND** no account lease is assigned and no alternate account is selected
- **AND** any existing ownership binding is retained

#### Scenario: The retry deadline restores the same owner

- **GIVEN** selection returned a transient deadline for a proven owner
- **WHEN** the request re-selects at or after the deadline within its budget
- **THEN** the original owner is eligible for normal admission
- **AND** selection still enforces account concurrency limits

#### Scenario: Persistent hard restriction still fails closed

- **GIVEN** the proven owner is paused, deactivated, quota-exceeded, rate-limited,
  expired, out of scope, or at a local cap
- **WHEN** selection runs
- **THEN** no alternate account is selected
