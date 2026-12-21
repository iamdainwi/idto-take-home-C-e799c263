Subject: Registry check failures and incorrect charges on 26–27 November

Hello Sorrel team,

I’m sorry our API failed during your batches and charged you for unsuccessful checks.

We reviewed both nights. On Friday, our service couldn’t read some LLP results. Other checks were temporarily unavailable or returned an error. We also saw failures during the day, so we have no evidence that moving your batch would solve this.

Of Friday’s 18 checks, nine completed. We recorded 44 charges because our billing code also counted 35 failed attempts, including retries. Those incorrect charges total INR 210 on Friday and another INR 30 on Thursday.

We’ve identified the changes needed to read the affected results and charge only for completed checks. We haven’t yet confirmed a deployment or billing adjustment.

For now, please pause automatic one-second retries. Keep the same submission ID and request details for each retry. Once we confirm the fix, space retries progressively farther apart for temporary errors and stop after a successful response, including a no-match result.

Thank you for flagging this and sharing examples.

IDTO Support
