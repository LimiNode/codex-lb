## Why

On beta.9, a pool with one active account and one paused account can appear
empty while the active account is in local transient backoff. The ordinary
request receives `no_accounts` and proxy health enters degraded mode.

## What Changes

- Return a typed transient failure and the recovery deadline when the sole
  ordinary candidate is temporarily backed off.
- Preserve the deadline through the existing HTTP, SSE and WebSocket responses.
- Use the existing request budget for waiting and normal selection for recovery.

## Capabilities

### Modified Capabilities

- `account-routing` exposes the sole-candidate transient recovery deadline.

## Impact

The change affects the selector and public proxy error handling. The
standalone correction leaves continuity ownership and warm connection
admission on the beta.9 policy. It introduces no persisted fields or settings.
