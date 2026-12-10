## ADDED Requirements

### Requirement: Ordinary sole-candidate transient backoff is reported with a deadline

When selection for an ordinary request has a single otherwise eligible account
in active transient error backoff, the proxy MUST preserve the backoff and report
`transient_backoff` if it cannot recover within the existing request budget.
The terminal HTTP, SSE or WebSocket error MUST carry the epoch-second
`resets_at` rounded up to the retry boundary. This transient selection state
alone MUST NOT put the proxy in degraded mode.

#### Scenario: An ordinary native Codex request sees a backed-off active account

- **GIVEN** one configured account is active and temporarily backed off
- **AND** another configured account is paused
- **WHEN** an ordinary native Responses request has insufficient budget to wait
- **THEN** the response carries `transient_backoff` and `resets_at`
- **AND** no new upstream request is made
- **AND** this local failure does not mark the proxy degraded

#### Scenario: An ordinary native Codex POST has already started its SSE body

- **GIVEN** a native Responses POST has started the SSE body while selection is waiting
- **WHEN** selection ends with `transient_backoff`
- **THEN** the terminal `response.failed` event includes `resets_at` in `response.error`

#### Scenario: Normal admission resumes after the backoff

- **GIVEN** the same account has an active transient backoff
- **WHEN** a request can wait for the deadline within its existing budget
- **THEN** the account becomes selectable through normal admission at or after the deadline
- **AND** the paused account remains unavailable
