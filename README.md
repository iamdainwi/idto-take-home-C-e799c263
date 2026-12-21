# IDTO take-home

This repository contains Parts 1–4 of the take-home: the registry wrapper,
incident investigation, service fix, and wrapper reliability work. The
assignment brief is at `../BRIEF.md` when working from this directory.

## Run locally

From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r starter/requirements.txt
```

In each of three new terminals, activate the environment and enter `starter/`
before starting a service:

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

Run the offline suite from `starter/` (with the environment active):

```bash
python -m pytest -v
```

The reported full run after adding the Part 4 circuit breaker was **84 passed,
0 failed, 12 warnings**. The warnings are Starlette `TestClient` deprecation
warnings. Rerun the full suite after reviewing the latest changes.

The AI use record, stuck log, API guide, and chronological prompt history are
under `docs/`.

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

Before the fix, the recorded regression run used:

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

The reported Part 4 full-suite run after the circuit breaker was added was:

```text
84 passed, 0 failed, 12 warnings
```

All 28 failures were behavioural assertions. The original also passed the
independent checks without a submission ID and the missing-organization check
on `/charge-log`. It returned an unbilled 502 on an upstream 503. The outage
regression caught raw HTML in logs and checked a fresh attempt after recovery.

## Time spent and remaining work

- Elapsed time reported at the documentation check: **1 hour 44 minutes,
  including breaks**. Active work time was not separately tracked.
- Rerun the full suite after reviewing the latest changes, then commit and push
  the remaining work.
- Final step: share the private repository with the reviewer named in the email
  and reply to that email with the repository link.
