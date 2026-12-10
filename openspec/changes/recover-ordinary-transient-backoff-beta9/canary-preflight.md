# R7 canary preflight

The read-only snapshot ended on 11 December 2026 at 01:19:52 MSK.
Both local image IDs and OCI revisions match the [runbook](canary.md).
The beta.9 container was running with zero Docker restarts.

## Launch configuration

| Area | Observed on beta.9 |
| --- | --- |
| Docker lifecycle | Standalone container. Default command, entrypoint, working directory and user. Restart policy `no`. No automatic removal or init override. |
| Network | Default `bridge` only. Published ports `0.0.0.0:2455` and `127.0.0.1:1455`. No custom DNS, DNS searches, extra hosts or network attachments. |
| State | Read-write local volume `codex-lb-data` at `/var/lib/codex-lb`. SQLite WAL, Alembic `20260913_000000_add_oidc_provider_flow`. About 1.92 GiB of files at inspection. |
| Environment | The sole container-level override is `CODEX_LB_HTTP_RESPONSES_SESSION_BRIDGE_ENABLED=false`. |
| Resources and privileges | No Docker CPU, memory, PID or ulimit overrides, device mappings, privilege or capability overrides, custom security options or read-only root filesystem. Shared memory 64 MiB. |
| Logs | Default `json-file` with no options. Application metrics are disabled. |

Image configuration comparison confirmed matching entrypoint, command, user,
working directory, health check, stop signal, exposed ports and declared
volumes. The candidate image sets `LANG=C.UTF-8` and uses Python 3.14.11
instead of the baseline's 3.14.7. These and the Python package checksum are
image defaults. Preserve the existing container-level bridge override.

Windows showed more than 110 GiB free on the local backup drive. The archive
and verified restore volume are created only after the owner authorizes
cutover. The independent terminal still needs an operator-side check.

## Baseline

Counts are request-log rows with deleted entries excluded. Overload is
`server_is_overloaded` in the upstream or surfaced error code, counted
once per row. Continuity covers codes containing `continuity`,
`previous_response` or `hard_affinity`. These counts measure logged outcomes.

| Window | Downstream / upstream | Requests | Success | Overload | Transient backoff | No accounts | Continuity errors |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 24 h | WS / WS | 2,814 | 2,694 | 1 | 0 | 0 | 0 |
| 24 h | HTTP / WS | 694 | 613 | 61 | 0 | 3 | 0 |
| 7 d | WS / WS | 17,028 | 15,604 | 748 | 0 | 83 | 71 |
| 7 d | HTTP / WS | 5,191 | 3,679 | 1,121 | 0 | 331 | 0 |
| 7 d | HTTP / HTTP | 118 | 111 | 0 | 0 | 0 | 0 |

The matching 24-hour Docker log slice contained six degraded warnings for
unavailable accounts and zero stale-lease reclamation messages. Warning
counts can include repeated reports of a single degraded period.

The current dashboard values were `relative_availability`, sticky threads,
WebSocket upstream, API-key authorization, one ACTIVE and one PAUSED
account, create cap 8 and stream cap 32. The recovery reserve used its
default of 1. During the canary, compare matching windows and transport
mix, and pair each timed backoff with the next observed successful turn
on the expected owner where available.
