# R6 warm owner routing audit

Variant C stays **HOLD**. The Linux run on `liminode/codex-lb:1.25.0-beta.9-ln.4`
passed all 18 cold-route cases and reproduced two warm-route failures. The
test layer adds pytest dependencies to the 16 original runtime layers. It
does not mount an application checkout. The runtime OCI revision is
`a41e7600f5ad9c1aaca1129cc265aa6316ecadf6`. The app tree matches PR #2 at
`373bd62cb324d118bd9ff191ed73eeb52d6ad554`.

The [warm controls](../../../tests/integration/test_overload_warm_paths.py)
establish a socket with an ordinary successful turn. Three real overload
terminals on independent SSE requests then build the account's backoff.
While the mock continues to reject new turns, each transport submits a
continuation with the first turn's response ID on the original connection.

| Transport | Dispatch before deadline | Early sends | Upstream errors | Deadline extension |
| --- | ---: | ---: | ---: | ---: |
| Native WebSocket | 29.684 s | 1 | 1 | 30.319 s |
| Native HTTP bridge | 29.284 s | 1 | 1 | 31.030 s |

Both recover on the same account after the fixture shortens the remaining
wait. The test only reports XFAIL after observing the premature dispatch,
the upstream overload and recovery. The [full Linux log](../../../docs/liminode/r6-qualification/linux-routes-C-cold-and-warm.log)
and [independent warm-only log](../../../docs/liminode/r6-qualification/linux-routes-C-warm.log)
record the observations. These tests demonstrate that a continuation can
extend a rolling deadline. They exercise one early turn per transport.

## Reproduce

```bash
docker build -f scripts/qualification/Dockerfile.tests \
  --build-arg RUNTIME=liminode/codex-lb:1.25.0-beta.9-ln.4 -t codex-lb-r6-c-tests .
docker run --rm --pull never --network none \
  -v "$PWD/tests:/app/tests:ro" -v "$PWD/pyproject.toml:/app/pyproject.toml:ro" \
  --entrypoint python codex-lb-r6-c-tests -m pytest -q -s -rx \
  -p no:cacheprovider --timeout=45 \
  tests/integration/test_overload_recovery_policy.py \
  tests/integration/test_overload_warm_paths.py
```

## Disposition

Fresh WebSocket and bridge reconnects re-enter account selection with
continuity constraints. Retained sockets can reach dispatch with a valid
owner and lease while that owner's runtime deadline is still active. The
[warm admission design](warm-dispatch-design.md) maps the direct and replay
paths, including the point where a local refusal must release the new
turn's resources without retiring the shared bridge or rolling back another
turn's durable state.

An early guard alone races with a backoff update during an admission wait.
A guard inside the bridge send exception handler would retire the shared
session as though the transport failed. The design calls for an early
budgeted wait, a final guard at dispatch, and a pre-dispatch settlement path
that preserves the deadline and monotonic retry generation. That change
and its cold/warm requalification are still pending.
