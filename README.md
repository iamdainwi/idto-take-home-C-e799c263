# IDTO take-home

The project covers all six parts of the [assignment](BRIEF.md), including
the registry wrapper, incident investigation, legacy service fix, reliability
controls, AI use log and customer documentation.

- [API guide](starter/docs/API.md) and [customer reply](starter/docs/CUSTOMER_REPLY.md)
- [Incident analysis](starter/docs/RCA.md) and [stuck log](starter/docs/STUCK_LOG.md)
- [AI use log](starter/docs/AI_USE.md) and [prompt history](starter/docs/AI_PROMPT_HISTORY.md)

## Run locally

Use Python 3.11 or later. Start from the repository root.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r starter/requirements.txt
```

In each of three new terminals, activate the environment and enter `starter/`
before starting a service. Start the mock first.

```bash
cd starter
source ../.venv/bin/activate
python -m uvicorn provider.mock_provider:app --port 9000
```

```bash
cd starter
source ../.venv/bin/activate
PROVIDER_URL=http://127.0.0.1:9000 python -m uvicorn service.app:app --port 8000
```

```bash
cd starter
source ../.venv/bin/activate
PROVIDER_URL=http://127.0.0.1:9000 python -m uvicorn wrapper.app:app --port 8001
```

Run the offline suite from `starter/` with the environment active. No servers are required.

```bash
python -m pytest -q
```

The full suite passed **84 tests** with 12 Starlette test client deprecation
warnings. This includes the circuit breaker tests.

## Design and assumptions

- The wrapper validates and normalizes registration numbers before calling the
  registry. It maps provider responses to the common envelope and charges INR
  6.00 only for completed found or no-match results.
- Customer submission IDs are scoped by organization. Matching successful
  requests replay without another charge; different bodies conflict. Errors are
  not cached.
- Provider call IDs are fresh UUIDs per attempt because provider keys are
  partner-scoped and must not leak one customer's result to another.
- The reliability policy allows up to three attempts for connection errors,
  connection timeouts, and pool timeouts. It never retries a delivered result,
  throttle, 5xx, or read/write timeout because delivery or billing may be
  uncertain. Attempts are bounded by 3.5 seconds each and an 11-second total
  request budget.
- Billing and submission state are in memory. Restarts and multiple workers do
  not share these guarantees.
- The process-local circuit breaker opens after three consecutive availability
  failures, rejects new lookups for 30 seconds, then admits one recovery probe.

## Part 3 regression evidence

The original service is preserved in Git at
`ca9a721f9a51fd2b2f0a68a9fe6174f9b37f2ddc`.

Run both commands below from `starter/`. The baseline uses a temporary export of the original service with the current tests.

```sh
PYTHON="$PWD/../.venv/bin/python"
BASE=$(mktemp -d)
git -C .. archive ca9a721:starter | tar -x -C "$BASE"
cp tests/conftest.py tests/test_service_regression.py "$BASE/tests/"
(cd "$BASE" && "$PYTHON" -m pytest -q --tb=no --disable-warnings --color=no tests/test_service_regression.py)
```

```text
FFFFFFFFFFFFFFFFFFFFFFF.FFFFF.                                           [100%]
=========================== short test summary info ============================
FAILED tests/test_service_regression.py::test_llp_schema_and_date - Assertion...
FAILED tests/test_service_regression.py::test_outage_then_recovery - assert '...
FAILED tests/test_service_regression.py::test_e214_retries_never_charge - Ass...
FAILED tests/test_service_regression.py::test_sensitive_logs - assert '27BRKN...
FAILED tests/test_service_regression.py::test_replay_and_isolation[found] - A...
FAILED tests/test_service_regression.py::test_replay_and_isolation[no-match]
FAILED tests/test_service_regression.py::test_normalized_input_and_conflicts
FAILED tests/test_service_regression.py::test_bad_request[org] - AssertionErr...
FAILED tests/test_service_regression.py::test_bad_request[empty] - AssertionE...
FAILED tests/test_service_regression.py::test_bad_request[json] - AssertionEr...
FAILED tests/test_service_regression.py::test_bad_request[array] - AssertionE...
FAILED tests/test_service_regression.py::test_bad_request[missing] - Assertio...
FAILED tests/test_service_regression.py::test_bad_request[format] - Assertion...
FAILED tests/test_service_regression.py::test_bad_request[director] - Asserti...
FAILED tests/test_service_regression.py::test_provider_errors[rejected] - Ass...
FAILED tests/test_service_regression.py::test_provider_errors[throttle] - Ass...
FAILED tests/test_service_regression.py::test_provider_errors[truncated] - As...
FAILED tests/test_service_regression.py::test_unusable_reply[missing] - Asser...
FAILED tests/test_service_regression.py::test_unusable_reply[incomplete] - As...
FAILED tests/test_service_regression.py::test_unusable_reply[unknown] - Asser...
FAILED tests/test_service_regression.py::test_unusable_reply[date] - Assertio...
FAILED tests/test_service_regression.py::test_concurrent_requests[False] - As...
FAILED tests/test_service_regression.py::test_concurrent_requests[True] - As...
FAILED tests/test_service_regression.py::test_transport_error[ReadTimeout-504-REGISTRY_TIMEOUT]
FAILED tests/test_service_regression.py::test_transport_error[ConnectError-502-REGISTRY_FAILURE]
FAILED tests/test_service_regression.py::test_parallel_replay - assert 5 == 1
FAILED tests/test_service_regression.py::test_invalid_unicode_cannot_be_charged_or_cached
FAILED tests/test_service_regression.py::test_throttle_in_successful_http_response
28 failed, 2 passed, 1 warning in 2.91s
```

After the fix, the recorded regression run used:

```sh
PYTHON="$PWD/../.venv/bin/python"
"$PYTHON" -m pytest -q --tb=no --disable-warnings --color=no tests/test_service_regression.py
```

```text
..............................                                           [100%]
30 passed, 1 warning in 3.20s
```

All 28 failures were behavioural assertions. The original also passed the
independent checks without a submission ID and the missing-organization check
on `/charge-log`. It returned an unbilled 502 on an upstream 503. The outage
regression caught raw HTML in logs and checked a fresh attempt after recovery.

## Time spent and remaining work

**Elapsed time including breaks was 2 hours, 59 minutes and 49 seconds.**
This covers the first commit at 10:56:50 IST through the documentation update
at 13:56:39 IST on 21 December 2026. It excludes work before the first commit.
Active work time was not tracked separately.

The demo uses process-local state. A production deployment with multiple
workers would need shared storage for billing and submission coordination.
