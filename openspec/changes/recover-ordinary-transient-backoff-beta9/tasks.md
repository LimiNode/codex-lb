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
- [x] 2.5 Build the release-based Docker image and verify rollback against the
      actual locally cached beta.9 image in isolated SQLite state. Published
      registry pull from Docker Hub remains unavailable.

## R3 qualification

- [x] 3.1 Unify eligibility, deadline, fallback-candidate, and `resets_at`
      backoff calculations and add exact-boundary tests.
- [x] 3.2 Add OCI revision/version/source labels and verify the final image
      source hash against the checkout.
- [x] 3.3 Run local HTTP/SSE/WebSocket transient-retry integration subsets.
- [x] 3.4 Produce deterministic 1/4/8/16/32 mock-upstream qualification data.
- [ ] 3.5 Run hosted Linux CI and real transport/load qualification.
- [x] 3.6 Verify image-level rollback against the locally cached published
      beta.9 image with an isolated account/sticky-session state. No production
      container or volume was touched.

## R4 experimental qualification

- [x] 4.1 Keep the arithmetic output explicitly labelled as an analytical
      reference model.
- [x] 4.2 Run the production LoadBalancer from the beta.9 and candidate images
      against the same local mock upstream at 1/4/8/16/32 clients.
- [x] 4.3 Preserve raw baseline/candidate results and image inspect output.
- [ ] 4.4 Run full proxy-route retry-budget qualification and hosted Linux CI.
- [x] 4.5 Decide whether hard-owner deadline extension needs a bounded retry
      coordination change after a full route-level experiment.

## R5 recovery policy

- [x] 5.1 Preserve the R4 control and prepare independent beta.9, ordinary-only,
      and ordinary plus hard-owner candidates.
- [x] 5.2 Keep proven continuity ownership during transient backoff and carry
      its deadline through the existing transport retry budget on fresh selection.
- [x] 5.3 Record selection, upstream, cancellation, and degradation events
      separately and repeat the component comparison in Linux.
- [x] 5.4 Qualify fresh selections on production proxy routes, including deadline waiting, budget
      exhaustion, cancellation, concurrency limits, and ownership.
- [x] 5.5 Check Actions availability, build versioned images, and verify
      isolated upgrade and rollback.
- [ ] 5.6 Qualify warm-connection reuse paths that do not re-enter selection
      before considering C for deployment.

## R6 warm reuse diagnosis

- [x] 6.1 Trace owner resolution, admission and dispatch for warm WebSocket,
      HTTP bridge, reconnect and replay.
- [x] 6.2 Record native warm WebSocket and HTTP bridge negative controls
      with a continuing upstream overload on the exact C image.
- [x] 6.3 Specify the dispatch guard, per-turn cleanup and replay fences.
- [ ] 6.4 Implement and requalify cold and warm routes, including a backoff
      update during admission and durable bridge cleanup.

## R7 dispatch correction

- [x] 7.1 Preserve the retry deadline through terminal SSE and add the native
      regression from the ordinary branch.
- [x] 7.2 Reuse the selector's deadline at the final WebSocket and HTTP bridge
      dispatch check, with budgeted waiting and per-turn settlement.
- [x] 7.3 Verify the final admission boundary, warm recovery, cancellation,
      reconnect and replay on isolated cold and warm route runs.
- [ ] 7.4 Fence rehydration of an unresolved provisional alias after restart
      or replica handoff, and verify that admitted siblings retain continuity.
- [ ] 7.5 Resolve the cold cap observation timeouts and complete backend CI.
