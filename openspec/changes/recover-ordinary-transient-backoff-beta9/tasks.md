## Implementation

- [x] 1.1 Resolve and record the true beta.9 release commit.
- [x] 1.2 Preserve the hard-owner patch on a release-based branch.
- [x] 1.3 Add typed ordinary transient-backoff selection with `resets_at`.
- [x] 1.4 Add selector, full LoadBalancer, transport-recovery, and response
      mapping regressions.
- [ ] 1.5 Add Linux integration and load-profile evidence.

## Verification

- [x] 2.1 Run focused unit and contract tests.
- [x] 2.2 Run lint, format, architecture, and targeted type checks.
- [x] 2.3 Validate this OpenSpec change strictly.
- [ ] 2.4 Run hosted CI and Linux transport/load qualification.
- [ ] 2.5 Build the release-based Docker image and verify rollback against the
      actual beta.9 image.
