# Factory change form

Fill in one form per change and paste it into a Factory chat with the line "Build this form."
Leave a field blank to accept the default shown.

## 1. What are you changing? (tick one)

- [ ] New desk: fill in sections 2-7
- [ ] Change a desk: name it, then fill in only the fields that change: `______`
- [ ] Pause / resume a desk: name it: `______`
- [ ] Close a desk: name it: `______` (bots frozen, code and history kept)
- [ ] Change an arena rule (seats, cull rules, paper bar, tick cadence, usage): say what and why: `______`
- [ ] Change an HQ role (Commissioner Shannon, the Referee, the Clock): section 8

## 2. Identity

| Field | Your answer | Default / rule |
|---|---|---|
| Name | | shown on the tracker |
| Plant id | | 2 lowercase letters, unused (taken: ka po dv) |
| Venue and data source | | public data whose terms allow automated use |
| One-line mission | | must name how it would make real dollars |

## 3. Money path (no blanks allowed)

| Field | Your answer |
|---|---|
| How it makes real money | |
| What the workers produce | |
| What only you can do | |
| Paper bar before real money | default: the arena's paper bar in FACTORY.md |

## 4. Schedule

| Field | Your answer | Default |
|---|---|---|
| Manager name | | Foreman ___ (Fable) |
| Shift cadence | | every hour (options: 1 h, 2 h, 4 h, 6 h, daily) |
| Seats | | 30 (22 quant, 8 forecasters; half Opus 5.5, half Sonnet 5.5) |
| Shift length cap | | 25 min |

## 5. Rules for this desk

| Field | Your answer | Default |
|---|---|---|
| Things it must never do | | hard rules 1-6 in FACTORY.md always apply |
| Data terms to respect | | only sources whose terms allow automated use |

## 6. Kill rule

| Field | Your answer | Default |
|---|---|---|
| Review date | | 4 weeks from start |
| Keep going only if | | the desk's early winners keep winning out of sample (scripts/persistence.py) |
| If it fails | | pause (schedule off, bots frozen, repo kept) |

## 7. Anything else

## 8. HQ role change

| Field | Your answer |
|---|---|
| Role | Commissioner Shannon / the Referee / the Clock / new HQ role |
| Change | rename, new job, new schedule, add, retire |
| New job, output, check | |

The Referee and the Clock cannot be removed: without them nothing is scored and nothing trades.

## Build checklist (Claude does this)

New desk: adapter in `engine/adapters/` with fixture tests; desk in `arena/config.json`; seats via
`scripts/new_bot.py`; `plants/<desk>/` with the manager file, LESSONS, NOTES; desk entry in
`state.json`; `scripts/roster.py` and `scripts/validate.py --strict` pass; schedule created; tracker
republished; first shift file exists.
