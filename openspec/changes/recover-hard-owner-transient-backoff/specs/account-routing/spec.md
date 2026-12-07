## ADDED Requirements

### Requirement: Hard continuity owners may use bounded transient-backoff fallback

When a resolved hard continuity owner is the sole candidate, selection MUST
allow the existing bounded transient-error backoff fallback when the owner is
otherwise eligible. The selector MUST NOT clear its error counters. Ordinary
account restrictions, preferences, and single-account routes MUST NOT establish
this exception.

#### Scenario: Active sole owner is in transient backoff

- **GIVEN** a resolved hard continuity owner is active
- **AND** its transient error count and timestamp place it inside local error backoff
- **AND** the request's candidate pool contains only that owner
- **WHEN** selection runs with hard-owner admission enabled
- **THEN** the owner is returned
- **AND** its transient error state remains unchanged

#### Scenario: Persisted owner unavailability still fails closed

- **GIVEN** a resolved hard continuity owner is paused, deactivated, rate-limited,
  quota-exceeded, or has expired credentials
- **WHEN** selection runs with hard-owner admission enabled
- **THEN** no account is returned
- **AND** the request is not rerouted to another account

#### Scenario: A healthy sibling remains preferred

- **GIVEN** a candidate pool contains a healthy sibling and a backed-off account
- **WHEN** selection runs with or without hard-owner admission enabled
- **THEN** the healthy sibling remains eligible and is selected according to the
  configured strategy

#### Scenario: An ordinary restriction does not establish ownership

- **GIVEN** account A is in transient backoff
- **AND** a request supplies A only as an ordinary account restriction or
  configured routing preference
- **WHEN** selection runs without proven hard ownership
- **THEN** A remains subject to normal transient-backoff filtering
- **AND** the selector does not admit A solely because the pool contains one
  account

### Requirement: Hard-owner admission is path-complete

The hard-owner admission flag MUST be propagated through hard-sticky,
required-owner bridge, pinned-owner, and unbound continuity selection paths.
Soft sticky preferences and unrestricted account pools MUST retain their
existing fallback semantics.

#### Scenario: Required-owner path retains continuity during backoff

- **GIVEN** a required continuity owner is active and in transient backoff
- **WHEN** bridge or unbound selection narrows the pool to that owner
- **THEN** selection returns the owner without selecting a sibling
