# HTTP bridge dispatch and recovery state

Variant C remains on **HOLD**. The late check described in the warm-path
audit runs after admission waits and durable writes. The bridge's send
exception handler marks the session closed and retires it after drain, so a
local account refusal needs its own pre-dispatch cleanup. Perform the check
before marking `on_send_started`, incrementing the attempt count, or arming
the watchdog. A prewarm frame also needs the check before its attempt is
marked. [Warm-path audit](warm-path-audit.md) ·
[Bridge send helper](../../../app/modules/proxy/_service/http_bridge/request_submit.py#L419) ·
[Bridge send wrapper](../../../app/modules/proxy/_service/http_bridge/request_submit.py#L2194) ·
[Bridge prewarm](../../../app/modules/proxy/_service/http_bridge/request_submit.py#L2411)

## Admission ordering

The final check reads the same replica-local error count and timestamp as
selection. Account health publishes both fields synchronously on the proxy's
event loop, before awaiting persistence. The final synchronous read after
the transport's awaited admission and durable work is the linearization
point. From there the sender records the attempt and calls the transport
without another admission await or owner change. Tests pause the transport
before the wire send and publish backoff on either side of this boundary.

An update that wins before the check prevents the send. An update that wins
after it applies to the next dispatch and lets the admitted attempt settle
normally. This keeps the account lock out of socket I/O. It also avoids
turning a slow send into a stall for health updates or sibling settlements.

While a native WebSocket turn waits for its owner, the proxy owns a downstream
receive task and cancels that wait on disconnect. The HTTP Responses startup
probe listens for ASGI disconnect until the local bridge hands off its first
event. A disconnect cancels and settles a pending probe instead of allowing
the bridge to start a turn once its deadline clears.

Bridge cleanup already rolls back certain operation rows and recovery journal
entries. A recovery turn-state alias registered during submission has its
own cancellation-specific rollback. Reuse its ownership receipt for a late
local refusal and exercise rollback failure against the existing fail-closed
contract. The verified replay circuit claim also advances a durable generation.
Check backoff before the claim. If a local refusal occurs after a successful
claim, preserve the monotonic generation and finish the attempt before the
wire. A subsequent replay needs a fresh proof and current generation. An
automatic capacity retry of the stale claim could be suppressed as though
another replay had consumed the opportunity. [Alias rollback](../../../app/modules/proxy/_service/http_bridge/request_submit.py#L2233) ·
[Submit rollback](../../../app/modules/proxy/_service/http_bridge/request_submit.py#L2674) ·
[Retry circuit generation](../../../app/modules/proxy/durable_bridge_repository.py#L772)

After cleanup, use the existing bridge pre-submit wait for a request that
can safely re-enter admission on the same owner. Retry with
`request_state.request_text` so a previous response ID injected by durable
hard-turn admission stays in the payload. [Submit retry](../../../app/modules/proxy/_service/http_bridge/streaming.py#L4589)

Budget exhaustion needs coverage at both client error boundaries. WebSocket
terminal rendering and bridge SSE rendering after a keepalive both need the
same `resets_at` as the initial JSON error. A local refusal should produce zero
new upstream attempts and zero new health writes. [WebSocket terminal](../../../app/modules/proxy/_service/websocket/mixin.py#L2792) ·
[Bridge SSE terminal](../../../app/modules/proxy/api.py#L8277)

## Regression scenarios

- Promote the warm controls to passing assertions when both transports block
  a request that arrives during backoff. Check the real upstream send count,
  deadline, owner, and continuation body. Repeat with budget available for
  recovery and with budget exhaustion. [Warm controls](../../../tests/integration/test_overload_warm_paths.py)
- Arm backoff after a turn passes the early check while it waits on the
  response-create gate. Hold the older upstream turn before `response.created`,
  trigger account backoff through unrelated upstream failures, then release
  the older turn through `response.created`. Delay its successful terminal
  until after the new turn is refused so its success cannot clear backoff
  before the check. Verify the older turn completes, the new turn never
  reaches the wire, and its gate and account lease are returned.
- At the bridge durable-write boundary, suspend after registering the recovery
  alias or claiming the replay generation. Arm backoff before releasing the
  boundary. Assert the attempt and watchdog stay unset, the operation and
  owned alias reach their pre-dispatch state, and a later valid continuation
  uses the same account. Verify a concurrent replay cannot use a stale
  generation and an ambiguous send still takes its existing settlement path.
- Exercise warm cancellation during the wait and forced close during the wait.
  Check reservation settlement, unchanged in-flight requests, and a strict
  same-owner reconnect or typed refusal. Repeat the cold transport, cap, quota,
  and existing replay control cases after the patch.
