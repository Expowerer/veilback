# Pulse / eNPS

A pulse wave is a short, repeated anonymous survey: eNPS (0-10) and agreement (1-5) questions, answered by the
whole active directory. On this branch the back end of slice 1 exists. The screens do not.

## What is built

| Part | Where | What it does |
|---|---|---|
| Schema | migrations 0053-0055 | a wave is a `cycle` row with `kind = 'pulse'`, so it reuses keys, holders, relay, reshuffle, unlock and destruction; `pulse_series` (the recurring survey), `pulse_wave` (one run), `pulse_wave_question` (frozen at launch); `pulse_audience` (who is asked, frozen at launch), `pulse_issuance` (who got a ballot: one per person per wave, no time column, no address); `pulse_result` |
| Database guards | 0053, 0054 | the kind is fixed once the cycle leaves draft; a pulse wave holds only the `pulse` signing key and has no 360 participant or issuance rows; a wave launches only with its questions and an audience count equal to the frozen audience; wave and questions cannot change after launch |
| Ballot binding | `veilback/core/blind_ballot.py`, `pulse_schema.py` | `pulse` is a ballot role. Every pulse ballot names the fixed target `pulse`, so the cycle id tells waves apart. The relay stores the usual commitment for that target. The answer schema is strict (version 1, kind `pulse`, salt, attempt, answers by question code) |
| Core rules | `veilback/core/pulse_aggregate.py` | eNPS (promoters 9-10, passives 7-8, detractors 0-6; blanks dropped; score rounded half-up from unrounded counts); agreement mean and distribution; trend points; segment suppression (written, not yet used) |
| Aggregation job | `veilback/jobs/pulse_aggregate_destroy.py` | called by the unlock worker for a pulse cycle; no command of its own; same preconditions as 360 (closed, relay flushed, reshuffled, not yet aggregated, shares that rebuild the key) |
| Retention | `retention_purge` class `pulse_results` | result cells kept 1825 days from aggregation |

## Thresholds and suppression

Thresholds are engine constants. A caller may raise one, never lower it.

| Constant | Value | Rule |
|---|---|---|
| `K_TOTAL` | 10 | fewer than 10 answers in a wave: the wave is abandoned. Answers are destroyed unread, only the counts are published. A question answered by fewer than 10 people is hidden. |
| `K_SEG` | 5 | (slice 2) a segment cell needs 5 answers. If the hidden cells together hold fewer than 5, the smallest shown cell is hidden too, so the hidden total cannot be worked out as "total minus shown". |
| `K_DELTA` | 3 | (slice 2) a segment trend is shown only if both waves have 5 or more and the two counts are equal or differ by at least 3. A difference of 1-2 would expose the few people who joined or left. |
| `K_THEME` | 5 | reserved for themes (not built) |

Aggregation also rejects:

- answers whose commitment does not match the wave;
- a second answer with the same salt (a replay).

It refuses to run when:

- more answers are valid than ballots were issued (possible tampering);
- more than max(2, 5%) of the answers fail the schema.

## Limited to test and dev

Pulse has not had an independent security review ([SECURITY.md](../SECURITY.md), item 3). On this branch a
wave cannot reach real mode:

- the web app has no route that creates, launches or issues ballots for a pulse wave;
- the unlock window refuses any cycle that is not a test cycle in test or dev mode.

The pulse aggregation job has no run-mode check of its own. The limit comes from the missing routes and the
test-cycle gate on the unlock window.

## Screens

The screens on this branch are still the demo: «Пульс-форма», «Пульс: конструктор», «Пульс: результати»
render fixed demo data with a «демо-дані» [demo data] chip, only in test mode. Save, launch, submit and
export are disabled. In other modes the routes do not exist.

TODO(release 0.1.4): screens
