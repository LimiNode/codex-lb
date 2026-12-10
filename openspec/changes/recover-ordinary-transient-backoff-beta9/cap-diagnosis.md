# R7 account-stream cap results

Each comparison uses the original beta.9 runtime (A) and the exact B runtime
`ln.5-ordinary`. There are 32 SSE contenders per case and one active synthetic
account. The holder budget is 28 seconds and the contender budget is 15 seconds
in both images. The fixture long hold budget lets the contender terminal
outcomes be observed before the upstream capacity is released.

## At capacity through the contender budget

At 12 seconds, both runtimes still held leases 1/2/4, with 1/2/4 actual
upstream arrivals respectively. No competitor completed and the selector
wrapper observed zero returned cap denials in that window. All 32 eventually
received an HTTP 200 SSE terminal `response.failed` in every case. The code
mix reflects where each request reached its deadline.

| Cap | A cap / timeout | B cap / timeout | Total actual upstream arrivals A / B | Client duration A (s) | Client duration B (s) |
| --- | --- | --- | --- | --- | --- |
| 1 | 19 / 13 | 32 / 0 | 1 / 1 | 17.852–19.804 | 17.818–19.333 |
| 2 | 1 / 31 | 0 / 32 | 2 / 2 | 18.169–24.439 | 17.697–24.061 |
| 4 | 0 / 32 | 27 / 5 | 4 / 4 | 17.924–24.108 | 18.219–24.355 |

`cap` is `account_stream_cap`, and `timeout` is `upstream_request_timeout`.
The holder completions and final zero stream leases were measured. The first
Pytest execution also hit the 45-second watchdog in cap-4 teardown in both
images after recording all route outcomes. The client duration includes proxy
ingress, local work and SSE delivery beyond the server's internally sampled
15-second request budget.

## Release at three seconds

Every contender got an SSE terminal in every case. Peak leases remained at
cap. All holders completed. Final leases were zero.

| Cap | A completed / cap / timeout | B completed / cap / timeout | Total actual upstream arrivals A / B |
| --- | --- | --- | --- |
| 1 | 2 / 0 / 30 | 3 / 0 / 29 | 3 / 4 |
| 2 | 8 / 24 / 0 | 7 / 25 / 0 | 10 / 9 |
| 4 | 9 / 23 / 0 | 10 / 22 / 0 | 13 / 14 |

The early-only rerun passed three measurement cases for each runtime. Here
"passed" means the diagnostic collected terminal outcomes and confirmed the
cap and cleanup invariants. It does not imply a successful completion for
every request.

## One-contender control

This control uses cap 1, the 10-second contender budget and 18-second holder
budget. The fixture observed the cap selection result by the three-second
release. The holder completed about 0.4 seconds after release. The waiting
contender remained local and received HTTP 429 `account_stream_cap` at
10.057 seconds on A and 10.089 seconds on B. No further upstream arrival was
observed, and leases returned to zero.

The shared sticky selection code can retry cap failures internally up to four
times, including persistence and refreshed account input. When that code
returns a cap failure, the streaming caller waits up to the smaller of 30
seconds and the remaining budget without a slot-release notification. If
selection itself expires, `upstream_request_timeout` reaches the client.
These paths explain why observing an attempt warning or releasing a holder
cannot establish prompt terminal delivery. The runs show the same mechanisms
on both images and no new cap bypass or stuck contender caused by B.
## Held cap-4 repeat

An isolated repeat with a 65-second Pytest watchdog, 36-second holder budget
and the same 15-second contender budget passed the complete pytest lifecycle
on both images. Only the four holders hit upstream and final leases were
zero. At the end of the hold, all 32 had terminated on both. A delivered 32
`upstream_request_timeout` events in 18.894–24.972 seconds. B delivered 19
`account_stream_cap` and 13 `upstream_request_timeout` events across
18.286–19.044 seconds. The earlier held run and this repeat establish the
observed timing range and show that the code mix varies by run.
[Reproduction, terminal measurements and synthetic logs](evidence/r7-cap-test-artifacts.zip)
