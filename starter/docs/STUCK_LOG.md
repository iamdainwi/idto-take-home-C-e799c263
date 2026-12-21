# Stuck log

## 1. A failed response still cost INR 6

I wanted to make sure unusable registry data could never trigger a charge.
I asked for a wrapper review. The initial tests passed, but the AI review
reproduced a 500 with invalid Unicode and found a charge in the ledger.
I asked for a fix and regression coverage.

The problem was the order of operations. A parsed record could still fail
when converted to response bytes. The AI-assisted fix renders the response
before billing or caching. The tests cover requests with and without a
submission ID and check that a later valid attempt succeeds.

Next time I would check the response, ledger and retry together whenever
a test exercises malformed data.

## 2. A conflicting request could slip through after a failure

I wanted to decide when a submission ID becomes reserved. After the AI
review called Part 1 complete, I raised the case of a different body arriving
while the first request was pending. If the first request failed, the second
could wake up to an empty cache and start a lookup. I asked for a regression
test and an explicit decision.

The fix in `1f27b79` compares the bodies before waiting. A mismatch gets
409 immediately. A matching request can wait and retry after failure.
The regression test holds the first request open and checks the conflict
before allowing the first request to succeed or fail.

Next time I would include both possible outcomes of the first request in
the initial concurrency tests.
