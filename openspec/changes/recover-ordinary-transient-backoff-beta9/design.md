Account selection reports the deadline for a sole eligible account in ordinary
transient backoff. The streaming retry path and WebSocket admission carry that
deadline through the existing request budgets and error builders. Selection
still applies persisted eligibility before considering runtime backoff.

A streaming HTTP response can begin before selection returns its error. The
API's existing conversion from a proxy exception to `response.failed` carries
the parsed `resets_at` into the SSE error, using the same builder as the direct
streaming retry path. A proxy error with an absent deadline has the existing
event shape.

Qualification uses a native Responses POST and WebSocket against loopback
Uvicorn with mock upstream traffic. The original beta.9 establishes the initial
regression. The first ordinary image isolates the SSE field loss.
