# polymarket desk notes

## From HQ

(nothing yet)

## Open questions (the researcher takes the top one)

1. Do the `feeSchedule.rate` values we read from Gamma match the published fee table by category, and are makers still free?
2. Is the NO-token book really the mirror of the YES book for every market we trade (we derive it)? Check the CLOB docs and one live example in a snapshot.
3. How long does resolution take after the end date, by category, and how often are 0.97+ outcomes overturned? The resolution-lag bots depend on it.
4. For neg-risk events, how do we know every outcome is listed in our universe? Is there a field on the event that says the set is complete?
5. PO-003 (Event sum dispersion) never traded in the synthetic world. Do live neg-risk events show YES sums more than 3 cents off 1?

## Findings

One line each: `- <date> <finding> -> <implication> <url>`

