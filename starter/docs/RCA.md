# Ticket #5823 — Failed registry checks and incorrect charges

Sorrel's Friday batch recorded **44 charges for 18 submissions**. Nine checks completed. The other 35 charges were for failed attempts (INR 210). Moving the batch would leave the parsing and billing defects in place. A second customer experienced both defects during the day.

## Timeline

Times follow [service.log](../support/service.log) in November 2026. The log gives no time zone. Line numbers include traceback lines. Code references use the original [service/app.py](../service/app.py).

| Date and time | Observation | Log lines |
|---|---|---|
| Wed 25, 18:32 | Version 2.9.4 starts with one worker. | 1 |
| Thu 26, 00:50–03:27 | Sorrel's LLP checks initially succeed. Upstream 503s appear at 02:04 and 02:13. A check succeeds at 02:26, then E214 recurs across five attempts at 02:34. | 2–103, especially 6–9, 30–83 |
| Fri 27, 00:54–03:47 | First observed LLP parsing failure at 01:03:58. SRL-7430 hits it at 01:22. SRL-7442 receives upstream 503s at 02:02. E214 returns at 02:35. Other checks succeed between failures. | 128–483, especially 132–140, 181–225, 275–308, 354–377 |
| Fri 27, 11:02–13:52 | Brightferry has two LLP crashes and one E214, each on a single attempt. | 488–496, 501–513 |
| Sat 28, 11:40 | Sorrel reports both nights and the Friday dashboard total. | [Ticket](../support/ticket.md) |

## Impact and reconciliation

Each request block contains one source reply and one access result. Count only explicit `charge_booked` entries at INR 6 each (code 13, 28–30). Group by organization and submission ID. Repeated IDs have matching logged inputs and follow the ticket's retry pattern. Each failed Sorrel submission has one initial attempt and four retries. No retry succeeded. The same registration appears under different IDs on the two nights (64, 354), so totals count submissions, not distinct businesses across days.

| Customer / date (log lines) | Submissions | Calls incl. retries | Retries | HTTP 200 / 500 / 502 | Charges / INR | Wrong charges / INR | Provider billable calls |
|---|---:|---:|---:|---:|---:|---:|---:|
| Sorrel Thu (2–103) | 16 | 28 | 12 | 13 / 0 / 15 | 18 / 108 | 5 / 30 | 13 |
| Sorrel Fri (128–483) | 18 | 54 | 36 | 9 / 30 / 15 | 44 / 264 | 35 / 210 | 39 |
| Brightferry Thu (104–127) | 6 | 6 | 0 | 6 / 0 / 0 | 6 / 36 | 0 / 0 | 6 |
| Brightferry Fri (484–521) | 7 | 7 | 0 | 4 / 2 / 1 | 7 / 42 | 3 / 18 | 6 |
| **Total** | **47** | **95** | **48** | **32 / 32 / 31** | **75 / 450** | **43 / 258** | **64** |

Of 47 submissions, 15 failed across 63 attempts. The 32 successful checks justify INR 192, including two valid no-match results (14–17, 431–434). Sorrel alone has 40 incorrect bookings worth INR 240 across both nights.

**Friday, Sorrel.** Nine successes cost INR 54. Six LLP submissions × five crashes and one E214 submission × five failures added 35 bookings. Two more submissions × five upstream 503s added none. Subtracting 18 from 44 understates the error because nine submissions never completed.

**Provider usage.** Code 46 sends no `X-Call-Id`. Under [provider rules](../provider/PROVIDER_DOCS.md) (17, 43, 49), all 32 successful and 32 locally crashed `DONE` calls count, including 24 retries of six LLP lookups. Neither the 11 E214 nor the 20 HTTP 503 replies qualify. No E388 occurred. These are expected usage counts. Obtain the usage statement and rate to verify supplier cost, and reconcile the customer ledger with invoices and credits before reporting any settlement.

## Causes and evidence

1. **The service assumes one entity format.** Thursday's LLP reply uses `EntityName`, `IncorpDate` and `EntityStatus` (7). Friday's LLP records use `entity_name`, `incorp_date` in ISO format and `entity_status` (133, 182, 489). Code 59–65 indexes the old keys directly. Lines 181–189 show a completed lookup, a charge, then `KeyError: 'EntityName'` at code 63 and HTTP 500. All 32 crashes follow this pattern. The exact format change time needs upstream release records.
2. **Two other failure paths produce HTTP 502.** Upstream HTTP 503 at 30–59 and 279–308 returns through code 49–50 before billing. SRL-7442 never reached entity parsing. Separately, HTTP 200 with `FAILED/E214` reaches code 53–54 and 33–38 (64–83, 354–373, 501–504). All three affected submissions end in 777. The duplicate warning appears even on first observed attempts. Code 46 sends only the registration number in the body. The note cannot establish customer duplication. Request upstream incident records and per-call traces to establish the 503 windows and E214 cause. Sparse samples establish neither continuous downtime nor scheduled maintenance.
3. **Billing runs on failed outcomes.** Code 54 explicitly sets `billed=True` on E214. The `finally` at 67–68 also books on exceptions. Compare 182–189 (500 with a booking), 355–357 (502 with a booking) and 280–281 (502 without one). The 500 has no reliable billing flag. Its ledger event proves the charge.
4. **Retries multiply the impact.** Code 42–46 and 67–68 use the ID for logging and billing only. There is no result lookup or in-flight coordination. Lines 181–225 show five outbound calls and five charges for one unchanged submission. Rapid retries amplify the original failures. A success cache alone cannot stop repeated parsing failures because errors must remain retryable.
5. **Separate privacy defect.** Code 43–48 writes full registrations, director names and raw replies (181–182, 279–280). This affects both organizations. Access logs and retention records are needed to assess who saw them.

## Proposed remediation and prevention

- Reconcile the 43 bookings against invoices, reverse or credit verified errors, and confirm corrections separately with each customer. Restrict existing logs, review access and remove sensitive copies under retention policy.
- Normalize and validate input before lookup. Accept both entity formats, validate required fields and dates, and preserve the existing response with DD/MM/YYYY dates. Require explicit `DONE` and an explicit entity or null. Map invalid input and E117 to 400, throttling to 429, E214, upstream 503 and unusable replies to 502, and timeouts to 504. Return unbilled envelopes on errors.
- Prepare the response before charging. Atomically record one charge and successful result per organization and submission ID. Compare normalized bodies, reject conflicts, coordinate matching concurrent requests and replay successes free. Release failures for fresh attempts. Use unique partner-wide call IDs and shared durable state across workers.
- Log only safe diagnostic fields. Test both schemas, no match, malformed data, both 502 paths, retries, concurrent replay, isolation and log redaction. Alert on any charge paired with an error, repeated schema failures and upstream 503 spikes. Track provider usage separately from customer charges.
