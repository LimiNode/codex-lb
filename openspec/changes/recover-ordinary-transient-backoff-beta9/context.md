The release source is `69f128afcbc616d9f8e924ca6583f7031d75cf82`. R6 uses
ordinary runtime revision `c2202103fe70efaa1f4d6f13daffae4fc4b3f67c`.
Paused accounts leave the candidate pool before selection. With one active
account in transient backoff, the selector can report when that account will
be available. Existing budget and retry logic consume that interval.

An example is a native Codex WebSocket that opens while the sole eligible
account has a 30-second hold and only 10 seconds of request budget. The
terminal error reports `transient_backoff` and its deadline. A native POST
can already be streaming when it reaches the same result. It carries the
deadline in the terminal SSE event. A later turn can recover on the same
live replica.

Reusing a warm upstream connection can skip new account selection in beta.9.
Warm WebSocket reuse and bridge reuse fall under the existing beta.9 policy.
The native regression uses a local mock and synthetic accounts inside a
network-isolated test container.

See [qualification](qualification.md) and [canary operations](canary.md).
