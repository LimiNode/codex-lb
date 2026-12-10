## Implementation

- [x] 1.1 Return a typed retry deadline for active sole-candidate backoff.
- [x] 1.2 Preserve the deadline on ordinary HTTP, SSE and WebSocket requests.
- [x] 1.3 Preserve the deadline when a late HTTP error becomes a native SSE terminal event.

## Qualification

- [ ] 2.1 Verify the native Codex route with synthetic API-key auth and matching routing settings.
- [ ] 2.2 Verify the original beta.9 negative control and compare routing safeguards.
- [ ] 2.3 Record source identity, reproducible Linux evidence and rollout limitations.
