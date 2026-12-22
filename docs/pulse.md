# Pulse / eNPS

A pulse wave is a short, repeated anonymous survey: eNPS (0-10) and agreement (1-5) questions, answered by the
whole active directory. Slice 1 is built: back end and screens.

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

Pulse has not had an independent security review ([SECURITY.md](../SECURITY.md), item 3). In real run mode:

- the launch of a wave is refused unless `SURVEYS_PULSE_REAL_LAUNCH=1` (default off);
- the unlock window refuses every cycle that is not a test cycle in test or dev mode, so a wave launched with that
  setting cannot have its results opened in this release.

The pulse aggregation job has no run-mode check of its own. The limit comes from the launch setting and the
test-cycle gate on the unlock window. In test mode a wave's name must start with `TEST`.

## Screens

| Screen | Who | What |
|---|---|---|
| «Пульс-форма», `/app/pulse` | every signed-in person | only their own open waves, and whether their ballot was taken |
| wave form, `/app/pulse/answer/<id>` | people in the wave's frozen audience | the questions (each may be left «Без відповіді»), sent encrypted from the browser |
| «Пульс: конструктор», `/app/pulse/new` | `surveys_admin` | the list of series; a new series from the catalogue: «eNPS» or «Пульс місяця» (eNPS + 3 agreement questions) |
| «Пульс: результати», `/app/pulse/results` | `surveys_admin`, `surveys_hr` | the same list; open a series |
| series page | `surveys_admin`, `surveys_hr` | its waves and the trend; the admin drafts a wave (name, closing date at least 3 workdays ahead). One open wave per series |
| wave page | `surveys_admin`, `surveys_hr` | the questions, counts, key-set code and holder fingerprints; the admin launches and closes |
| wave results and CSV | `surveys_admin`, `surveys_hr` | only after close and aggregation; hidden cells stay hidden in both; each export is audited |

- A launch freezes the audience (the whole directory at that moment) and needs key holders as a 360 cycle does, or
  [test keys](test-mode.md#test-keys-launch-and-unlock-without-key-holders).
- A wave is closed by hand with «Закрити хвилю». The closing date does not close it.
- Results are opened on «Відкриття результатів» like a 360 cycle
  ([operator-guide.md](operator-guide.md#unlock-worker-and-reshuffle)).
- No notification mail is sent for a wave. The wave page shows the key-set code for your own announcement.
- Segments and free text are not built.
