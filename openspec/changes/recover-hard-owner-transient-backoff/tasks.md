## Implementation

- [ ] 1.1 Add `hard_owner_pool` to canonical account selection and admit the
      sole candidate only through the existing transient-backoff fallback.
- [ ] 1.2 Thread the flag through hard-sticky, required-owner, pinned-owner,
      bridge, and unbound selection paths.
- [ ] 1.3 Add unit and contract regressions for active backoff recovery,
      persisted unavailability, and multi-account behavior.
- [ ] 1.4 Write the audit report with baseline, root cause, upstream review,
      local verification, and deployment/rollback instructions.

## Verification

- [ ] 2.1 Run focused selection regressions and the relevant unit suite.
- [ ] 2.2 Run lint/format/type checks available in the repository.
- [ ] 2.3 Validate OpenSpec requirements and document unavailable checks.
- [ ] 2.4 Build or smoke-test Docker only in an isolated test environment if
      the local Docker daemon is available. Do not deploy production.
