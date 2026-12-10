# R4 experimental overload qualification

This qualification runs the production `LoadBalancer` from each image in an
isolated container. The harness creates one synthetic `ACTIVE` account and one
`PAUSED` account, uses an injected virtual clock, and serves a local aiohttp
mock upstream. The mock exposes HTTP 503/200, SSE, WebSocket, delayed
cancellation, and recovery responses. No database, credential, or real OpenAI
endpoint is used.

The normative routing contract is in
[the account-routing change spec](../../openspec/changes/recover-ordinary-transient-backoff-beta9/specs/account-routing/spec.md).

The harness source is
[experimental_overload.py](../../scripts/qualification/experimental_overload.py).
The arithmetic output from
[overload_recovery.py](../../scripts/qualification/overload_recovery.py) is
labelled `analytical_reference_model` and is not included as an experimental
measurement.

## Reproduction

Both runs used the same mounted harness and client profiles `1,4,8,16,32`.

```text
docker run --rm -v <checkout>/scripts/qualification:/qualification:ro \
  -v <results>:/results -w /app --entrypoint python \
  ghcr.io/soju06/codex-lb:1.25.0-beta.9 \
  /qualification/experimental_overload.py --variant baseline \
  --output /results/baseline.json

docker run --rm -v <checkout>/scripts/qualification:/qualification:ro \
  -v <results>:/results -w /app --entrypoint python \
  liminode/codex-lb:1.25.0-beta.9-ln.3 \
  /qualification/experimental_overload.py --variant candidate \
  --output /results/candidate.json
```

The raw outputs are [baseline.json](r4-qualification/baseline.json) and
[candidate.json](r4-qualification/candidate.json). The exact image inspect
records are [baseline-image-inspect.json](r4-qualification/baseline-image-inspect.json)
and [candidate-image-inspect.json](r4-qualification/candidate-image-inspect.json).

## Ordinary pool results

Each client starts after three normal `record_error_backoff` calls. The
resulting deadline is 120 virtual seconds. The candidate consumes the typed
deadline and makes one blocked selection followed by one recovered selection.
The baseline polls once per virtual second because its error has no deadline.

| Clients | Baseline selection attempts | Candidate selection attempts | Baseline generic errors | Candidate typed errors | Baseline degraded transitions | Candidate degraded transitions |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 121 | 2 | 120 | 1 | 121 | 0 |
| 4 | 484 | 8 | 480 | 4 | 481 | 0 |
| 8 | 968 | 16 | 960 | 8 | 961 | 0 |
| 16 | 1936 | 32 | 1920 | 16 | 1921 | 0 |
| 32 | 3872 | 64 | 3840 | 32 | 3841 | 0 |

Both variants sent one successful HTTP request per client after recovery. The
candidate returned `transient_backoff` before the deadline, remained unavailable
at `deadline - 0.001`, and admitted the active account at the exact deadline.
The paused account remained paused. The measured virtual recovery latency was
120 seconds at p50, p95, and p99 for every profile.

## Hard-owner results

The scenario sends four hard-owner requests per virtual second for eight
seconds while the mock returns HTTP 503. The candidate admitted 32 owned
requests, kept the peak concurrent leases at 4, and recovered ordinary traffic
at the final deadline. New hard-owner errors extended the ordinary deadline
from 120 to 307 virtual seconds, an observed extension of 187 seconds. The
baseline admitted no hard-owner requests because the continuity patch is not in
the original beta.9 image. This is a measured interaction that remains an
operational risk requiring a bounded retry policy decision.

## Transport and cancellation observations

The local mock returned successful SSE and WebSocket responses after recovery
for both variants. A delayed HTTP request was cancelled and its lease was
released. The final stream lease count was zero. These calls exercise the
production `LoadBalancer` and real local transport sockets. They do not start
the full FastAPI proxy route or its authentication/database stack, so full
proxy-route end-to-end qualification remains pending.

The harness does not implement a transport retry budget. Its raw output marks
`retry_budget_supported` as false and `retry_budget_exhausted` as null rather
than claiming a passing budget test.

## Result

The executable experiment reproduces the original ordinary-pool defect on the
beta.9 image and distinguishes the candidate behavior with measured requests,
selection outcomes, degradation transitions, lease counts, and deadline
extension. Hosted Linux CI, full FastAPI HTTP/SSE/WebSocket route qualification,
and a retry-budget experiment remain outstanding. The release stays at
`HOLD — ADDITIONAL EVIDENCE REQUIRED`.
