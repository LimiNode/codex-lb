## Why

In the released `v1.25.0-beta.9`, administrative filtering removes paused
accounts before canonical selection. When the remaining active account is in
transient error backoff, the selector returns generic `No available accounts`
and the service enters degraded mode. This hides the local recovery deadline
and makes ordinary first-turn requests indistinguishable from a permanently
empty pool.

R4 also reproduced hard-owner failures advancing the shared transient
deadline. Recovery must preserve the owner's identity and use the same local
availability gates as an ordinary sole-candidate pool.

## What Changes

- Base the corrective branch on the actual release commit
  `69f128afcbc616d9f8e924ca6583f7031d75cf82`.
- Return a typed `transient_backoff` selection failure with the nearest local
  retry deadline when a sole ordinary candidate is in transient backoff.
- Carry the same typed result through proven hard-owner selection and defer
  upstream dispatch until the owner is eligible.
- Check the bound owner's transient deadline at new WebSocket and HTTP
  bridge dispatch, including reuse and replay. Keep the existing request
  budget and release the new turn's resources on local refusal.
- Preserve hard status, quota, credentials, model scope, API-key scope, caps,
  and continuity restrictions.
- Keep the existing transport recovery loop able to wait for the deadline and
  select again after the backoff expires.
- Add full LoadBalancer regressions proving the state is produced by repeated
  error handling, does not mark degraded mode, and recovers after expiry.

## Impact

During an active sole-account backoff, the response carries the reason and
deadline so clients and existing bounded transport recovery can retry safely.
