# IDTO take-home — Prompt and response history

This companion to [AI_USE.md](AI_USE.md) covers the available ChatGPT conversation. Prompts and replies are condensed in chronological order. Test counts and completion statements reflect what I reported at each step, including an assessment corrected later.

## Part 1 — Wrapper and CI

### 1. Does my current wrapper comply with all the Part 1 requirements?

I reported 25 passing tests and three gaps. I reproduced an HTTP 500 that still recorded a charge when the registry returned invalid Unicode. I also found that the UUID decision lacked documentation and that raw identifiers could leak into logs.

### 2. Prevent charges for unusable responses, document UUID deduplication and harden logging.

I moved response rendering ahead of billing and caching, documented why each outbound attempt gets a fresh UUID, and removed untrusted identifiers and response fields from logs. Three new regression cases brought the full suite to 31 passing tests.

### 3. Is Part 1 complete? Suggest a commit message without committing.

I said Part 1 was complete and suggested “feat(wrapper): implement registry validation API with billing and idempotency”. That assessment missed the concurrent conflict described next.

### 4. What happens when a different body uses an in-flight ID and the first request fails?

You pointed out that a waiting request could proceed with different input after the first failure. I changed the wrapper to compare bodies immediately and return 409 for a conflict. Matching requests still wait and can retry after failure. Both outcomes of the original request were tested. All 32 tests passed.

### 5. Write GitHub Actions.

I added a workflow for pushes, pull requests and manual runs on Python 3.11 and 3.13. I validated the YAML and reported 32 passing tests locally on Python 3.13. GitHub-hosted execution was unverified.

## Parts 2 and 3 — Investigation and service fix

### 6. Investigate ticket #5823 and prepare the engineering RCA and customer reply.

I reconciled 95 requests across two customers. Friday’s 44 Sorrel charges included nine completed checks and 35 failed attempts, worth INR 210 in incorrect charges. Across the full log, I found 43 incorrect bookings worth INR 258. I distinguished parsing failures, upstream errors, unconditional billing, retry amplification and sensitive logging. I drafted the RCA and a 179-word email. The evidence did not establish scheduled maintenance or refunds.

### 7. Give me the Part 2 commit message.

I suggested “docs: investigate registry check failures and incorrect billing (Part 2)” and summarized the supporting evidence, billing reconciliation, prevention measures and customer response.

### 8. Fix the existing service, preserve compatibility and record before-and-after regression results.

I verified the original service was preserved in Git. I added support for both entity formats, retained the legacy dates and charge list, and fixed validation, billing, replay, concurrent requests and logging. The original passed two regression cases and failed 28 behavioural assertions. The fix passed all 30 cases and the full 62-test suite. I documented both runs and flagged process-local state as a limitation.

## Part 4 — Reliability

### 9. Implement the wrapper deadlines and billing-safe retries, then run the full suite.

I added a 3.5-second attempt limit and an 11-second request budget. I allowed two retries for connection or pool failures before transmission, with fresh call IDs and delays of 250 and 500 milliseconds. Delivered responses, throttles and uncertain read/write timeouts were excluded from automatic retries. I reported 76 passing tests and 12 warnings. The optional breaker was still outstanding.

## Parts 5 and 6 — Documentation

### 10. Create AI_USE.md from real prompts and verified events.

I drafted a short log with four prompt excerpts, the missed in-flight conflict and decisions you retained. I excluded the claim that AI originated the instruction against pushing because I could only verify your instructions in the available conversation.

### 11. Create STUCK_LOG.md without inventing personal experiences.

I identified the in-flight conflict as a difficulty you explicitly raised. I asked which other issues you personally encountered, offering invalid Unicode, incident billing reconciliation and timeout testing as possibilities. I did not create the file during that exchange.

### 12. Complete the customer API guide and put the project README in starter.

I asked for actual time spent because the brief contained estimates. You asked me to calculate elapsed time from the first commit. I reported 1 hour 44 minutes at that documentation check, including any breaks. I created the API guide and starter README, preserved the root README and regression results, and checked the examples against the offline mock and the documentation links.

## Part 4 bonus — Circuit breaker

### 13. Implement the circuit breaker.

I added a process-local breaker that opens after three consecutive availability failures. It returns an unbilled 503 for new lookups during a 30-second pause, then admits one recovery probe. Cached replays and conflicts still work. I updated the documentation and added eight tests. The full suite passed all 84 tests with 12 warnings.
