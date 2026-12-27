# Review by a support colleague

A person judges whether the made-up tickets look real and whether the prepared replies are good enough (issue #60).
The first round was an AI review, accepted by the owner. Before real customers: two support colleagues, who do not talk to each other about it.

## Make the form

From the reports of [acceptance runs with real Claude](acceptance.md), in the folder `adapter-osticket`:

```sh
uv run python -m ticket_set.review_form REPORT.json --out state/review/2027-01 --always shop_parcel_missing_absence_mail
```

Several reports can be named one after the other. The folder must be new or empty, so that no earlier key is lost.

- `review-form.html`: 10 different tickets, then all open conversations and 8 accepted ones, mixed. It does not say which
  is which, and holds no verdict of the second AI. It needs no internet and no installation.
- `key.json`: which case is behind each number, and whether it was open. **Do not give it to the colleague.**

For the same case on the same osTicket version, the newest report counts. A case that was open and passed only when it was
repeated without a change is still open: leave the report of the repetition out. Texts that the program had rejected are
not shown: no person would have seen them. Where the program stored a warning note instead of Claude's text, the form says so;
the text of that note is not in the report. Held-out cases are refused. `--tickets`, `--accepted` and `--seed` change the
choice.

## Review

1. Send `review-form.html` to the colleague. It opens in every browser.
2. The colleague needs 1.5 to 2 hours. The browser remembers the answers on that computer.
3. They choose **Save answers** and send `answers.json` back.
4. Compare it with `key.json`. The value of `form` must be the same in both files. A "no" becomes a correction of the prompt, the ticket or the check. An accepted text that the
   colleague refuses is the most important find: the second AI has missed something.

**An AI can read the form first.** It must not see `key.json` or the reports. Its answers are an AI review: they find
mistakes early and do not replace the colleague. First time on 2026-12-27: 19 of 25 conversations good, 2 not, 4 for a person; of the
10 tickets 8 real, 2 partly. All findings were compared with the articles: two points came from the form itself
(ticket fields and a number were not shown) and one from a help article without a warning. These are corrected.

With two colleagues: compare their answers before anybody explains them. Where they differ, the question is unclear, or the
case is really open.
