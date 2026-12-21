# Registry validation API

Base path: `/v1`. All requests and responses use JSON unless stated otherwise.

## Validate a registration number

`POST /v1/validate`

Headers:

| Header | Required | Meaning |
|---|---:|---|
| `X-Org-Id` | Yes | Customer organization identifier. |
| `X-Submission-Id` | No | Customer idempotency key, scoped to the organization. |

Request:

```json
{
  "registration_number": "27BRKN2014PC481",
  "purpose": "vendor onboarding"
}
```

`purpose` is optional free text. It is not sent to the registry and is not
returned. The registration number is trimmed and uppercased before validation
against the required 15-character format.

Found company (`200`):

```json
{
  "status": "success",
  "error_code": null,
  "message": "Company found.",
  "data": {
    "registration_number_masked": "27**********481",
    "entity_name": "QUORVIN TEXTILES PRIVATE LIMITED",
    "incorporated_on": "2014-03-17",
    "entity_status": "LIVE"
  },
  "billed": true
}
```

No match also returns HTTP 200 with `error_code: "NO_MATCH"`, `data: null`,
and `billed: true`.

All validation errors use the common envelope (`status`, `error_code`,
`message`, `data`, `billed`). Error responses have `data: null`.

| HTTP | `error_code` | Meaning | Customer charged? |
|---:|---|---|---:|
| 400 | `MALFORMED_REQUEST` | Missing organization header, invalid/missing body or registration number, or provider rejection. | No |
| 409 | `SUBMISSION_CONFLICT` | The organization reused a submission ID with a different request body. | No |
| 429 | `REGISTRY_THROTTLED` | The registry throttled the lookup. | No |
| 502 | `REGISTRY_FAILURE` | The registry returned an error or unusable response, or connection retries were exhausted. | No |
| 503 | `REGISTRY_DOWN` | The circuit breaker is open and rejected a new lookup. | No |
| 504 | `REGISTRY_TIMEOUT` | The attempt or overall request budget expired. | No |

## Submission IDs and replay

The key is the pair `(X-Org-Id, X-Submission-Id)`. A successful result or
`NO_MATCH` is remembered. A matching repeat returns the original result with
`billed: false` and `"replayed": true`; it is not charged again. A different
body returns `409 SUBMISSION_CONFLICT`. Request validation happens before this
lookup. Errors are not cached; after an error has completed, a new request can
try again.

## Billing

`GET /v1/billing` requires `X-Org-Id`. Success returns plain JSON, not the common
envelope. Amounts are strings with two decimal places.

```json
{
  "org_id": "org_demo",
  "currency": "INR",
  "total": "12.00",
  "charges": [
    {"submission_id": "s-1", "error_code": null, "amount": "6.00"},
    {"submission_id": null, "error_code": "NO_MATCH", "amount": "6.00"}
  ]
}
```

Each newly completed company-found or no-match lookup costs INR 6.00. Replays
and errors are not charged to the customer. Missing `X-Org-Id` returns the
`MALFORMED_REQUEST` envelope with HTTP 400.

## Timeouts and retries

The wrapper allows up to 3.5 seconds for one provider attempt and 11 seconds
for the whole request, including queueing, in-flight waiting, and backoff. It
makes at most three attempts, waiting 250 ms and then 500 ms between eligible
attempts. The remaining overall budget can shorten an attempt or prevent a
retry.

It retries only failures known to happen before transmission: connection
errors, connection timeouts, and connection-pool timeouts. It does not retry
read/write timeouts, HTTP 429, provider `E388`, HTTP 5xx, malformed responses,
or unusable data. Those cases may represent a delivered, throttled, or billable
provider request. Each attempt uses a new provider `X-Call-Id`; the wrapper
does not automatically repeat a delivered lookup. A timeout returns HTTP 504
with `REGISTRY_TIMEOUT` and `billed: false`.

The process-local circuit breaker opens after three consecutive provider
availability failures. For 30 seconds it rejects new lookups with HTTP 503 and
`REGISTRY_DOWN` without billing the customer, then allows one recovery probe.
Cached replays and submission conflicts continue to be handled before a new
provider lookup. The breaker state, billing ledger, and submission cache are in
memory and are not shared across process restarts or multiple workers.
