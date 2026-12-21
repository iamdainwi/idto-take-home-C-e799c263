# AI use log

I used AI to save time understanding the assignment, avoid missing requirements,
organize the work, and help with implementation and review so I could spend more
time solving the problem. The wrapper code was generated with the Hydrogen model
in Antigravity. I used Astra and ChatGPT for explanation, code review, test
planning, and documentation. I now understand the implementation and why its
main decisions were made. I will review the final changes and rerun all tests.

Prompts that materially influenced the work (condensed from the conversation):

1. Help me understand the take-home and its requirements.
2. Explain how to build Part 1.
3. Check whether the wrapper covers Part 1.
4. Investigate ticket #5823 and prepare the RCA and customer reply.
5. Implement Part 4's bounded timeouts and billing-safe retries.

One AI review said Part 1 was complete before the concurrent in-flight body
conflict had been covered. I asked what happened if a different body reused an
in-flight ID and the first request failed. The gap was identified, the wrapper
was changed to reject the conflicting request immediately, and both success and
failure cases were tested. This corrected the earlier completion assessment.

I did not delegate final review, deciding whether to accept generated changes,
or making commits and pushes. I want to inspect the work and rerun tests before
committing. AI helped me move through the brief faster; test results and my
review are still part of deciding whether the work is ready.
