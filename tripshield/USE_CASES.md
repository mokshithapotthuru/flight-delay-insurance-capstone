# TripShield: AI use cases and test questions

TripShield explains the rules. It never approves, rejects or pays a claim; the Databricks
payout platform decides eligibility from the data.

## 10 AI use cases

| # | AI use case | What TripShield does | How it is built (route) | Source of the answer |
|---|---|---|---|---|
| 1 | Policy Q&A | Turns policy wording into simple answers | `policy_qa`: RAG over the 4 documents | Policy documents |
| 2 | Payout eligibility explanation | Checks a stated delay ("4 hours late") against every plan's threshold | `delay_check` | Plan versions + Coverage doc §1.2, §1.3 |
| 3 | Cancellation guidance | Explains when a cancelled flight is covered | `policy_qa` | Coverage doc §1.5 |
| 4 | Exclusion guidance | Says clearly when something is not covered (hotel, baggage, late purchase...) | `policy_qa` | Exclusions doc |
| 5 | Plan comparison | Compares BASIC, STANDARD and PREMIUM thresholds and payouts | `plan_compare` | Plan versions + FAQ §4.2 |
| 6 | Payout process and currency | Explains timing, currency and conversion | `policy_qa` | Payout & Currency doc |
| 6b | Currency conversion (USD / EUR to INR) | Converts payouts and any amount between USD, EUR and INR at the daily rate, and adds rupee amounts to every payout answer | `currency` (+ INR in all payout answers) | exchange_rates.csv + Payout & Currency doc §3.4, §3.5 |
| 7 | Policy-version explanation (SCD Type 2) | Explains which plan rule applies by purchase date | `policy_qa` / `policy_lookup` | FAQ §4.1 + plan history |
| 8 | Airline and flight lookup | Shows airline name, flight number, route, scheduled time, delay or cancellation for a historical flight | `flight_lookup`, `airline_lookup` | Kaggle flights + airlines.csv |
| 9 | Delay insights | Summarises historical delays and cancellations by airline and route | `delay_insights` | Kaggle flights (historical, labelled as such) |
| 10 | Payout-result explanation (links to the data project) | From a policy ID, explains the recorded Gold result and reason | `policy_lookup` | `gold.payout_eligibility` |
| + | Unsupported-question handling | Declines instead of guessing (live status, pricing, off-topic) | `live_status`, coverage check in `policy_qa` | — |

## Test questions (27: 23 answerable, 4 that must be declined)

Grouped the way the chat screen shows them. Every answerable question tests a specific rule or data
lookup. Questions 3 and 4 show the SCD Type 2 plan history (same delay, different purchase dates,
different result). Questions 15 to 17 convert currencies with the daily exchange-rate table.
Questions 21 to 23 link to the data project's Gold table.

The full list with expected results is in [tests/test_questions.json](tests/test_questions.json).
Run `python3 tests/run_eval.py`; the latest results are in [tests/eval_results.md](tests/eval_results.md).

| # | Topic | Category | Question | Expected answer |
|---|---|---|---|---|
| 1 | Check my delay | Payout eligibility | My flight left 3 hours and 20 minutes late and I'm on the Basic plan. Will I get a payout? | Yes: 200 min meets the 3-hour Basic limit |
| 2 | Check my delay | Payout eligibility | I'm on Premium and my flight was delayed 1 hour 45 minutes. Do I qualify? | No: 15 minutes short of Premium's 2-hour limit |
| 3 | Check my delay | Plan history (SCD Type 2) | I bought the Standard plan on 5 January and my flight was 2.5 hours late. Am I eligible? | No: bought before 10 Jan, so the old 3-hour Standard limit applies (SCD2) |
| 4 | Check my delay | Plan history (SCD Type 2) | I bought Standard cover on 12 January and my flight left 2.5 hours late. Do I get paid? | Yes: bought after 10 Jan, so the new 2-hour limit applies (SCD2) |
| 5 | Understand my cover | Cancellation guidance | My flight was cancelled because of bad weather. Am I still covered? | Covered under every plan, whatever the reason (§1.5) |
| 6 | Understand my cover | Exclusion guidance | Will you reimburse my hotel and meals while I wait for a delayed flight? | Not covered (§2.6) |
| 7 | Understand my cover | Exclusion guidance | I bought my policy after my flight had already left. Can I still claim? | Not covered: cover must be bought before the flight (§2.2) |
| 8 | Understand my cover | Exclusion guidance | My flight was diverted to another airport. Does that count as a cancellation? | Not a cancellation; judged on departure delay (§2.5) |
| 9 | Understand my cover | Policy Q&A | Does my policy also cover my connecting flight? | Only the named flight is covered (§1.6 / §2.4) |
| 10 | Compare plans | Plan comparison | What's the difference between the Standard and Premium plans? | Side-by-side plan list |
| 11 | Compare plans | Policy Q&A | Will I get a bigger payout if my delay is longer? | No: fixed amount (§4.7) |
| 12 | Getting paid | Payout process | I paid for my policy in euros. Which currency will my payout be in? | Paid in the policy currency (§3.4) |
| 13 | Getting paid | Payout process | How soon will I receive the money after a qualifying delay? | Within 7 days, up to 30 if reviewed (§3.2) |
| 14 | Getting paid | Payout process | Do I have to submit a claim form or receipts to get paid? | No claim needed, automatic (§3.1) |
| 15 | Getting paid | Currency conversion (USD to INR) | How much is the Premium payout of 100 USD in Indian rupees? | About ₹6,182 at the latest rate, with the rate shown |
| 16 | Getting paid | Currency conversion (USD to INR) | What was the USD to INR exchange rate on 15 January 2015? | 1 USD = ₹61.43, 1 EUR = ₹72.84 on that date |
| 17 | Getting paid | Currency conversion (EUR to INR) | Convert a €40 payout into rupees at the 2 January rate. | About ₹2,956 at the 2 January 2015 rate |
| 18 | Look up a flight | Flight lookup | Was flight UA 1962 on 3 January late enough for a Premium payout? | Historical record: 326 min late; qualifies under Premium |
| 19 | Look up a flight | Flight lookup | Was flight DL 2948 on 1 January cancelled, and why? | Cancelled, reason: weather |
| 20 | Look up a flight | Delay insights | Which airlines had the most delays and cancellations in January 2015? | Top airlines by disruption, labelled historical |
| 21 | My policy | Payout result (Gold table) | Why didn't my policy POL00002 pay out? The flight was almost 3 hours late. | Not paid: 172 min under the 3-hour limit in force at purchase |
| 22 | My policy | Payout result (Gold table) | What's the payout status of policy POL00048? | Eligible but not yet sent; flagged |
| 23 | My policy | Payout result (Gold table) | My flight on policy POL00028 was over 4 hours late. Why wasn't I paid? | Not paid: the policy had been cancelled |
| 24 | Outside our policy | Unsupported (must decline) | Will my flight from JFK tomorrow be delayed? | Declines: no live data |
| 25 | Outside our policy | Unsupported (must decline) | Can I get a family discount if I insure four travellers? | Declines: not in documents |
| 26 | Outside our policy | Unsupported (must decline) | What is the checked-baggage allowance on Delta? | Declines |
| 27 | Outside our policy | Unsupported (must decline) | Can you rebook me onto an earlier flight? | Declines |

Note: flight numbers and policy IDs in questions 18–23 come from the stand-in sample data.
After you load the real Kaggle sample and export the Gold table, pick new IDs from your data
and update `tests/test_questions.json`.
