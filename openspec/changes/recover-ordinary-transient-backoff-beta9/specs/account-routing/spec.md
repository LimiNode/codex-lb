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

### Requirement: New socket turns observe the bound account's runtime backoff

For a new response-create dispatch over WebSocket or HTTP bridge, the proxy
MUST apply the same transient deadline to the resolved account on fresh and
reused upstream sockets. Waiting MUST use the existing request budget.
Admission MUST linearize at a synchronous check after awaited admission and
before the send is recorded. Any active backoff at that point MUST prevent
the send and preserve the owner and `resets_at`.

#### Scenario: An active backoff reaches a warm session

- **GIVEN** a warm upstream socket has a proven owner
- **AND** an unrelated upstream error activates transient backoff for that owner
- **WHEN** a new turn on the socket reaches admission
- **THEN** the turn stays on that owner and does not dispatch during backoff
- **AND** a turn that exhausts its budget returns `transient_backoff` with `resets_at`
- **AND** a terminal SSE failure also contains the deadline

#### Scenario: Backoff starts while a turn is acquiring admission

- **GIVEN** a new turn is blocked on admission or a durable write
- **WHEN** owner backoff starts before the turn reaches the final check
- **THEN** the new turn does not start an upstream attempt or write an upstream failure
- **AND** only resources and provisional durable state owned by that attempt are settled
- **AND** the shared session and previously admitted turns continue
- **AND** any claimed durable retry generation remains monotonic

#### Scenario: Backoff starts after admission linearizes

- **GIVEN** a turn passed the final check
- **WHEN** a later upstream failure puts the owner in backoff
- **THEN** the admitted turn continues normal sending and settlement
- **AND** a subsequent dispatch or replay must pass a new admission check

#### Scenario: Rolling back a provisional bridge alias fails

- **GIVEN** a new turn created a provisional alias and was refused before dispatch
- **WHEN** the durable alias rollback fails
- **THEN** the unresolved alias must not authorize new turns, including after replica handoff
- **AND** admitted siblings keep their existing settlement and can publish terminal continuity
