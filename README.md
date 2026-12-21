# Starter pack

Everything runs offline. Python 3.11+. Time: must-do core about 6 hours, total about 8, stop at 9 (see `BRIEF.md`).

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export PYTHONDONTWRITEBYTECODE=1

uvicorn provider.mock_provider:app --port 9000                            # terminal 1: mock provider
PROVIDER_URL=http://127.0.0.1:9000 uvicorn service.app:app --port 8000    # terminal 2: current service
PROVIDER_URL=http://127.0.0.1:9000 uvicorn wrapper.app:app --port 8001    # terminal 3: your wrapper, once it exists
pytest                                                                     # tests, no servers needed
```

`requirements.txt` pins the exact versions we tested. On them `pytest` prints a `StarletteDeprecationWarning` about using `httpx` with the test client, and, once your code passes a `timeout` to the test client, one more `StarletteDeprecationWarning` per call saying not to use `timeout` with it. Both are expected and harmless; ignore them.

Try it:

```bash
curl -s localhost:8000/screen -H 'Content-Type: application/json' \
  -H 'X-Org-Id: org_demo' -H 'X-Submission-Id: SUB-1' -d '{"registration_number": "27BRKN2014PC481"}'
curl -s localhost:8000/charge-log -H 'X-Org-Id: org_demo'
curl -s -X POST localhost:9000/_mode/slow
```

## Layout

| Path | What it is |
|---|---|
| `common/envelope.py` | Our standard response envelope and error codes. Reuse it. |
| `provider/mock_provider.py` | Mock of the third-party registry provider. |
| `provider/PROVIDER_DOCS.md` | The provider's partner docs. |
| `service/app.py` | The current integration, live with customers today. |
| `support/ticket.md` | The customer ticket. |
| `support/service.log` | Logs from the current service, Wed 25 Nov evening to Fri 27 Nov. |
| `tests/` | `conftest.py` wires the service and your wrapper to the mock in-process. `helpers.py` checks the envelope. |
| `wrapper/` | Create this. Your new integration (Part 1). |
| `docs/` | Create this. Your documents (Parts 2, 5 and 6). |

## Wrapper deduplication

The wrapper generates a fresh UUID v4 for the provider's `X-Call-Id` on each
outbound attempt. The provider shares one key space across all our customers.
Forwarding a submission ID directly could return another organization's result
when two customers choose the same ID.

Within one wrapper process, we coordinate concurrent requests and cache successful
lookups (including `NO_MATCH`) by organization and submission ID. Matching replays
skip the provider and incur no additional charge. Failed attempts leave no cached
result. A retry gets a new UUID, as the provider requires after a timeout.
While a lookup is in progress, a different normalized body for the same key
immediately returns 409, even if the lookup later fails. Matching requests wait
and can retry after failure. Once a failed lookup finishes, a new request can
reuse the key with any valid body. Requests without a submission ID are independent.

The ledger and submission cache live in memory. Restarting the process clears
both, and separate workers do not share them.

## Part 3 — Ticket #5823 regression runs

The original service is preserved in Git at `ca9a721f9a51fd2b2f0a68a9fe6174f9b37f2ddc`.
Run from `starter/` with the repository's virtual environment at `../.venv`.
The baseline uses a temporary export and the same fixture and tests as the fix.
Both runs below used Python 3.13.15. Pytest's short summary omits captured logs
because the original service printed sensitive input and raw replies.

### Before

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
FAILED tests/test_service_regression.py::test_concurrent_requests[True] - Ass...
FAILED tests/test_service_regression.py::test_transport_error[ReadTimeout-504-REGISTRY_TIMEOUT]
FAILED tests/test_service_regression.py::test_transport_error[ConnectError-502-REGISTRY_FAILURE]
FAILED tests/test_service_regression.py::test_parallel_replay - assert 5 == 1
FAILED tests/test_service_regression.py::test_invalid_unicode_cannot_be_charged_or_cached
FAILED tests/test_service_regression.py::test_throttle_in_successful_http_response
28 failed, 2 passed, 1 warning in 2.91s
```

All 28 failures were assertion failures. The original already passed the independent
checks without a submission ID and the missing-organization check on /charge-log.
It also correctly returned an unbilled 502 on upstream 503. The outage regression
caught the raw HTML in logs and verifies a fresh attempt after recovery.

### After

```sh
PYTHON="$PWD/../.venv/bin/python"
"$PYTHON" -m pytest -q --tb=no --disable-warnings --color=no tests/test_service_regression.py
```

```text
..............................                                           [100%]
30 passed, 1 warning in 3.20s
```

### Service behaviour and limits

The service accepts both entity formats and renders the legacy response before
booking a charge. Only a valid result or explicit no-match can be charged.
A matching concurrent request waits for the owner and retries if the owner fails.
A different body conflicts immediately. The comparison uses a digest of the full
JSON object after normalizing only the registration number. Each actual lookup
uses a fresh provider UUID for the same partner-scope reasons as the wrapper.

The ledger, successful submissions and in-flight coordination are local to one
process. Multiple workers or restarts require a shared transactional ledger and
submission store for the same guarantees. Upstream outages and E214 can still
occur. The service returns an unbilled error and permits a later attempt.

## Part 4 — Wrapper deadlines and retries

`POST /v1/validate` starts an **11-second** deadline before reading the body.
It includes waiting for a matching submission, worker queue time, provider calls
and backoff. Each attempt gets at most **3.5 seconds**, capped by the remaining
budget. A monotonic clock determines the remaining time. HTTPX applies timeouts
per I/O phase, so an asynchronous timer also bounds the whole attempt and a
second timer bounds the request. Expiry returns HTTP 504, `REGISTRY_TIMEOUT`,
with `billed: false`. An expired waiter leaves the original lookup alone.

| Outcome | Automatic retry policy |
|---|---|
| Connect error, connect timeout or pool timeout | Up to two retries (three attempts total). Wait 250 ms then 500 ms to give connectivity or the pool time to recover. Stop if the next delay would consume the remaining budget. |
| Read/write timeout or attempt timer expires | Return 504. The request may already have reached the provider. |
| HTTP 429 or E388 inside HTTP 200 | Return 429 immediately. Every throttle consumes provider quota. |
| Any other delivered response, including 5xx, malformed JSON or unusable DONE | No retry. A delivered answer may be cached or billable. |
| Other transport failure | Return 502 because delivery is uncertain. |

Only failures before sending are automatically retried. Exhausted connection
errors return 502 and exhausted timeouts return 504. Each attempt gets a new
`X-Call-Id`. A timeout before delivery leaves no stored key under the provider
contract. Reusing a delivered key would replay its answer. The wrapper never
automatically repeats a delivered lookup. A fresh client request after failure
also gets a new key. Only a successful final result can book a customer charge.

A synchronous HTTP worker can finish after the caller times out. Only the
awaiting request can publish a result or charge, so a late worker cannot do
either. A fresh submission after an ambiguous timeout may still consume provider
quota if the earlier call completed upstream.

The offline tests use HTTPX MockTransport because Starlette TestClient ignores
HTTP timeouts. A virtual clock checks the 3.5 + 0.25 + 3.5 + 0.5 + 3.25 second
schedule. Short real timers check stalled I/O, backoff and submission waiting.
