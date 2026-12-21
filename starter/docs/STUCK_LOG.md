# Stuck log

## 1. Invalid provider data still caused a charge

**Trying to do:** Make sure a successful HTTP response with unusable entity data
could not produce a customer charge.

**What I tried:** I reproduced an HTTP 500 caused by invalid Unicode and checked
the order of response rendering, billing, and submission caching.

**How I got unstuck:** I moved response rendering ahead of billing and caching,
then added a regression test for the unusable response.

**Next time:** I would test malformed and unencodable provider data before
considering the success path complete.

## 2. A different body reused an in-flight submission ID

**Trying to do:** Decide the correct behaviour when two concurrent requests used
the same submission ID with different bodies.

**What I tried:** After an initial review called Part 1 complete, I raised the
case where the first request failed while the second request was waiting.

**How I got unstuck:** I compared the body as soon as the ID was found in flight,
returned 409 for a mismatch, and tested both success and failure of the first
request. The fix was committed as `1f27b79`.

**Next time:** I would include in-flight conflicts and first-request failures in
the original idempotency test plan.

## 3. Bounding the whole request, not only provider I/O

**Trying to do:** Enforce the 11-second budget when time was also spent waiting
for a worker, a concurrent submission, or a retry delay.

**What I tried:** I separated the per-attempt timeout from the overall deadline
and exercised timeouts, backoff, late replies, and concurrent waiting with
offline transports and simulated time.

**How I got unstuck:** I used a monotonic deadline and tests for budget expiry
during provider calls and waits, then checked the full suite.

**Next time:** I would define the budget boundary before implementing retries so
queueing and waiting are included from the start.
