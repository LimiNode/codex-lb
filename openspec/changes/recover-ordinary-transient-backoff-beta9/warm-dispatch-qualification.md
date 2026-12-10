# R7 dispatch qualification for C

C remains **HOLD**. This branch carries the native POST/SSE deadline fix
and uses the selector's replica-local deadline at the WebSocket and HTTP
bridge send boundary. See [the admission ordering](warm-dispatch-design.md)
and [the account-routing contract](specs/account-routing/spec.md).

## Exact image

- Image `liminode/codex-lb:1.25.0-beta.9-ln.7`
- Local ID `sha256:ed347b75eacc2481dbbd10822ceb6a6540476fa507032874bfb7636807f1f617`
- OCI revision `83e42d5e2cbd5f84e760aa5f55883631035acf6c`

The test image preserved all 16 runtime layers and added only the test
environment from the existing frozen lock. SHA-256 hashes of the changed
application files matched the clean detached build. [Provenance](r7-evidence/image-source-ln7.log)

The image passed 12 warm and four native cases, 486 selector, Responses
contract, transient retry and targeted bridge cases, and 64 bridge
session lifecycle cases. Some targeted bridge cases overlap. The full cold
route file reported 15 passes and three cap observation timeouts.
[Warm and native](r7-evidence/linux-warm-and-native.log) ·
[Selector, contract and bridge cases](r7-evidence/linux-regression.log) ·
[Cold routes](r7-evidence/linux-cold.log)

Ruff lint and format, targeted ty, strict validation of this OpenSpec
change, proxy architecture, cancellation safety, timing seams and settings
tiers passed. OpenSpec main spec validation passed all 65 specs.

## What the tests exercise

- Both reused transports wait for the owner when budget permits and
  preserve the deadline on a local terminal error when the budget expires.
  The original upstream connection and continuation anchor are checked.
- The final check rejects a new turn when backoff begins during admission.
  A sibling that already sent can finish. A send that crossed admission before
  the health update can finish even if the frame has yet to reach the wire.
- Downstream WebSocket and HTTP disconnects settle a persisted API-key
  reservation and leave no later upstream send. Reconnect waits for and
  returns to the same owner.
- The HTTP bridge tests cover pre-dispatch alias rollback, a late refusal
  after a durable generation claim, and fresh-upstream replay. Refusing
  a dispatch does not decrement the generation or record an upstream error.

The warm regression suite runs through the native FastAPI routes on Uvicorn
with a loopback mock, independent upstream errors and synthetic credentials.
It checks real arrivals. The fixture can shorten the remaining deadline to
exercise recovery without a 30-second delay. Boundary tests use explicit
events to order the health update and send. [Warm cases](../../../tests/integration/test_overload_warm_paths.py)

## Linux reproduction

Build the image from the runtime revision named in the provenance log. The
test Dockerfile adds the frozen development dependencies without changing
the application layer.

```bash
revision=83e42d5e2cbd5f84e760aa5f55883631035acf6c
runtime=liminode/codex-lb:1.25.0-beta.9-ln.7
git worktree add --detach /tmp/codex-lb-r7-c-runtime "$revision"
docker build --build-arg VCS_REF="$revision" --build-arg OCI_VERSION=1.25.0-beta.9-ln.7 \
  --build-arg OCI_SOURCE=https://github.com/LimiNode/codex-lb -t "$runtime" \
  /tmp/codex-lb-r7-c-runtime
docker build -f scripts/qualification/Dockerfile.tests --build-arg RUNTIME="$runtime" \
  -t codex-lb-r7-c-tests .

r7_pytest() {
  docker run --rm --pull never --network none --cpus=3 --memory=3g \
    -v "$PWD/tests:/app/tests:ro" -v "$PWD/pyproject.toml:/app/pyproject.toml:ro" \
    --entrypoint python codex-lb-r7-c-tests -m pytest -q -p no:cacheprovider \
    --timeout=65 --show-capture=no "$@"
}
r7_pytest tests/integration/test_overload_warm_paths.py \
  tests/integration/test_native_ordinary_backoff.py
r7_pytest tests/integration/test_overload_recovery_policy.py
r7_pytest tests/unit/test_load_balancer.py tests/unit/test_load_balancer_contract.py \
  tests/unit/test_proxy_api_responses_contract.py tests/integration/test_proxy_transient_retry.py \
  tests/unit/test_proxy_http_bridge.py::test_recovery_submit_interruption_after_alias_commit_preserves_ownership \
  tests/unit/test_proxy_http_bridge.py::test_retry_http_bridge_request_on_fresh_upstream_replays_retry_safe_injection_without_anchor
```

## Qualification constraints

The R6 cap fixture waits for 32 returned cap denials in 12 seconds.
The R7 A/B diagnosis follows the contenders to their terminal outcomes and
measures actual upstream arrivals. The scoped contract suite cannot replace
the full backend run or hosted CI. GitHub Actions permissions were enabled
and the workflow registry had no workflows or runs.

An earlier source-overlay run had two test-environment failures involving
discovery of the packaged native-egress helper, also reproduced on the
previous C image. Both tests passed on the first R7 image with PATH set to
the test and Python environments so the intended Python mocks took effect.

The DB fault test covers a failure while rolling back a provisional alias.
The affected replica refuses new turns on the unresolved canonical session
while admitted siblings can finish and publish terminal continuity. A
durable alias can survive a persistent rollback failure. Rehydration of that
row by a different replica or after restart still needs a durable fence
and a cross-replica test. Keep C on HOLD for deployment.
