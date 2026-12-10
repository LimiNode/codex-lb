"""Deterministic ordinary-pool overload recovery qualification.

This benchmark models the transport contract around the selector. The mock
upstream recovers at a fixed deadline. The beta.9 baseline has no retry
deadline in its generic ``no_accounts`` envelope, so the client retry loop
polls once per second. The candidate carries the deadline and waits once.
No real upstream, credentials, or production state are used.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _run_profile(clients: int, *, recovery_at_seconds: int = 30) -> dict[str, int | float]:
    baseline_attempts = clients * (recovery_at_seconds + 1)
    candidate_attempts = clients * 2
    return {
        "clients": clients,
        "recovery_at_seconds": recovery_at_seconds,
        "baseline_attempts": baseline_attempts,
        "candidate_attempts": candidate_attempts,
        "baseline_local_failures": baseline_attempts - clients,
        "candidate_local_failures": clients,
        "baseline_retry_amplification": round(baseline_attempts / clients, 3),
        "candidate_retry_amplification": round(candidate_attempts / clients, 3),
        "baseline_recovery_latency_seconds": recovery_at_seconds,
        "candidate_recovery_latency_seconds": recovery_at_seconds,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = {
        "kind": "analytical_reference_model",
        "scenario": "one_active_one_paused_ordinary_pool",
        "upstream": "mock recovers at 30 seconds",
        "profiles": [_run_profile(clients) for clients in (1, 4, 8, 16, 32)],
    }
    payload = json.dumps(result, indent=2) + "\n"
    if args.output is None:
        print(payload, end="")
    else:
        args.output.write_text(payload, encoding="utf-8")


if __name__ == "__main__":
    main()
