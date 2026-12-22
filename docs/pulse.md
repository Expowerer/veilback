# Pulse / eNPS

A pulse wave is a short, repeated anonymous survey: eNPS (0-10) and agreement (1-5) questions, answered by the
whole active directory or a chosen part of it. Built: back end and screens, with one optional breakdown and one optional open question.

## What is built

| Part | Where | What it does |
|---|---|---|
| Schema | migrations 0053-0055, 0058, 0066, 0071, 0078, 0081 | a wave is a `cycle` row with `kind = 'pulse'`, so it reuses keys, holders, relay, reshuffle, unlock and destruction; `pulse_series` (the recurring survey), `pulse_wave` (one run), `pulse_wave_question` (frozen at launch); `pulse_audience` (who is asked, frozen at launch), `pulse_issuance` (who got a ballot: one per person per wave, no time column, no address); `pulse_result` |
| Database guards | 0053, 0054 | the kind is fixed once the cycle leaves draft; a pulse wave holds only the `pulse` signing key and has no 360 participant or issuance rows; a wave launches only with its questions and an audience count equal to the frozen audience; wave and questions cannot change after launch |
| Ballot binding | `veilback/core/blind_ballot.py`, `pulse_schema.py` | `pulse` is a ballot role. Every pulse ballot names the fixed target `pulse`, so the cycle id tells waves apart. The relay stores the usual commitment for that target. The answer schema is strict (version 1, kind `pulse`, salt, attempt, answers by question code) |
| Core rules | `veilback/core/pulse_aggregate.py` | eNPS (promoters 9-10, passives 7-8, detractors 0-6; blanks dropped; score rounded half-up from unrounded counts); agreement mean and distribution; trend points; segment suppression |
| Aggregation job | `veilback/jobs/pulse_aggregate_destroy.py` | called by the unlock worker for a pulse cycle; no command of its own; same preconditions as 360 (closed, relay flushed, reshuffled, not yet aggregated, shares that rebuild the key) |
| Retention | `retention_purge` class `pulse_results` | result cells kept 1825 days from aggregation |

## Thresholds and suppression

Thresholds are engine constants. A caller may raise one, never lower it.

| Constant | Value | Rule |
|---|---|---|
| `K_TOTAL` | 10 | fewer than 10 answers in a wave: the wave is abandoned. Answers are destroyed unread, only the counts are published. A question answered by fewer than 10 people is hidden. |
| `K_SEG` | 5 | a department cell needs 5 answers, and the other rules of [Results by department](#results-by-department). |
| `K_DELTA` | 3 | (no trend by department is built) a segment trend would be shown only if both waves have 5 or more and the two counts are equal or differ by at least 3. A difference of 1-2 would expose the few people who joined or left. |
| `K_THEME` | 5 | reserved for themes (not built) |

Aggregation also rejects:

- answers whose commitment does not match the wave;
- a second answer with the same salt (a replay).

It refuses to run when:

- more answers are valid than ballots were issued (possible tampering);
- more than max(2, 5%) of the answers fail the schema.

## Results by department

Off by default. `SURVEYS_PULSE_SEGMENTS=1` turns it on for waves **launched** while it is set; in real run mode the
process refuses to start with it. A wave launched without it behaves as before in every step.

| Step | What happens |
|---|---|
| launch | each person's `directory.department` is frozen in `pulse_audience.seg_label` (empty: «Без підрозділу»), and the headcount per department in `pulse_segment_frame`. Both cannot change afterwards |
| form | the person sees their own department only, and is told that it is sent with the answer |
| answer | the browser puts `{"department": label}` inside the encrypted payload; the job accepts exactly one label of the wave's frame, anything else is a rejected ballot |
| job | for each question whose total is shown, one cell per department: `n` and the score, no distribution |
| results page and CSV | a table of department, `n`, score; a hidden cell says «приховано» and has no number |

A cell is hidden when:

- it has fewer than 5 answers;
- it is needed to protect other hidden cells: what is hidden together (total minus shown) must be nothing, or at least 5
  answers; otherwise the smallest shown cell is hidden too, and so on.

If any department has more counted answers than it has people, every department cell of the wave is hidden; the total
stays. The same happens when, for any question, a department would be hidden because its answers are uniform at one end
rather than because of size alone: which departments are hidden would itself tell who answered uniformly. No departments are written for an abandoned wave. There is no trend by department. The department rows of a
result are kept like the total; the person-to-department rows are destroyed with the roster.

Known limits:

- The department label is self-declared. A few colluding people who send one department's label with scores they know
  can work out the one other answer in that department.
- One extra label in a fully answered department (more answers than people) hides the whole breakdown.
- **The department is what the browser says.** A changed browser can send another department of the frame. As long as
  that department's count stays within its headcount, nobody can detect it.
- In a group of 5, each member, knowing their own answer, learns the average of the other 4.
- Two waves compared by hand can show how a person who moved between departments answered. No trend is drawn, but both
  result tables exist.
- Until aggregation the web role can see which people of a department took a ballot (not what they answered).
- A department's figure for one question and its `n` for another can differ by people who left a question blank.

## Ballot issuance and retry

One person gets one signature per wave. The response that carries it can be lost on the network, so the request can be
repeated (migration 0058):

| Request | Answer |
|---|---|
| first one | the signature; the row in `pulse_issuance` keeps the SHA-256 of the blinded message |
| again, same blinded message | the same signature (RSA signing is deterministic); no second row |
| again, another blinded message | refused (409), so nobody gets signatures on two messages |
| row issued before 0058 (no hash) | refused (409) |
| wave no longer launched | refused (403) |

Two requests of one person at the same moment are put in order by the primary key: one claims the row, the other waits
and is then treated as a repeat.

**The stored hash does not link a person to a ballot.** The blinded message is `m * r^e mod n`, where `m` is the encoded
ballot and `r` a random factor that never leaves the browser. For every ballot in the wave some `r` gives exactly this
blinded message, so the message, and its hash, fit all ballots equally well, even for someone who holds the signing key.
The server saw the blinded message at issuance anyway. This would break if:

- the blinding factor (or its inverse), the prepared message, its nonce or the unblinded signature were stored or logged
  next to the person;
- the browser's random numbers were predictable, or the signing key malformed on purpose;
- a time or order were stored with the row and compared with arrivals at the relay.

**Deletion.** A database trigger clears the hash in the transaction that takes the wave out of `launched`. The issuance
rows follow at aggregation. As with any deleted value, database backups and logs keep it until they expire.

**In the browser.** The blinded message and the blinding inverse, and later the signature, the prepared message and the salt,
are kept in the tab's sessionStorage, never in localStorage. They are written before the request that needs them. After a
network failure the person presses «Надіслати» [Send] again and the same message is sent. This also works after a reload of
the same tab, but the answers must be marked again: **the answer itself is never stored.** The secrets are removed as soon as
the answer is stored or refused, when the server says that another ballot was issued, and when the page is opened for another
person or after the wave has closed.

**A closed tab loses them.** If a ballot was already issued and the answer not yet stored, that person cannot answer this wave
any more: nobody can recover the ballot, and a new one is refused. If the answer had reached the relay and only its
confirmation was lost, it still counts. The page tells people not to close the tab until it says the answer was sent.

Until they are removed, the secrets can be read on that device: by a script of this site in the same tab, or by someone
who uses the open tab. A browser may also write sessionStorage to disk to restore tabs after a crash. The blinding inverse
never leaves the browser. localStorage keeps only "sent" or "failed", the checked key code and, in test waves, the receipt hash.

## Limited to test and dev

Pulse has not had an independent security review ([SECURITY.md](../SECURITY.md), item 3). It runs only in test and
dev mode. In real run mode:

- the launch of a wave is refused («У реальному режимі пульс вимкнено…»);
- a process started with the old setting `SURVEYS_PULSE_REAL_LAUNCH=1` refuses to start;
- a wave is never marked as a real cycle (the database refuses it), so the unlock window refuses it too.

In test mode a wave's name must start with `TEST`.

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

- «Кого опитати» [Whom to ask] is chosen with the draft: the whole company, departments, or a pasted list of people. At least
  10 people are needed at launch. A small audience mostly shows totals only, because groups under 5 stay hidden.
- A launch freezes the audience and needs key holders as a 360 cycle does, or
  [test keys](test-mode.md#test-keys-launch-and-unlock-without-key-holders).
- A wave is closed by hand with «Закрити хвилю», or shortly after its closing date when the
  [unlock service](operator-guide.md#unlock-service-test-and-dev) runs. The date can be tomorrow in test and dev mode.
- Results are opened on «Відкриття результатів» like a 360 cycle
  ([operator-guide.md](operator-guide.md#unlock-worker-and-reshuffle)).
- The people asked get the same neutral mails as in a 360 cycle (invitation, reminders, closing), and «Нагадати» [Remind] works once a
  day. No mail or page says who answered. The wave page shows the key-set code for your own announcement.
- Results by department are optional ([above](#results-by-department)). A wave has at most one breakdown: department,
  location or length of service (migration 0071). The rules of [Results by department](#results-by-department) hold for each.
- A wave can have one open question. The texts are shown only when at least 10 people wrote one, in random order, without
  a group or a score. Below 10 they are destroyed unread.
- A lost ballot can be re-issued once by HR on «Допомога учасникам». Each re-issue raises both thresholds of that wave by one,
  because the lost answer may have arrived after all.
- A wave does not launch while another wave with a different breakdown asks some of the same people, or did so in the last 30
  days (migration 0081). With a chosen audience it also does not launch when the two groups of people differ by only 1 to 4.
  The rule has known gaps; see SECURITY.md.
- «Заповнити за тих, хто не відповідав» [Fill in for those who did not answer] is a test button for waves with system-held keys; real mode has none. A filled
  person can no longer answer, so the testers answer first.
