# Changelog

## v0.1.18 (2026-12-23)

- Cycle setup, participants: every question ("remove the selected", "remove all", remove one person or reviewer, add the
  whole company on top) is brought on screen below the header, with the focus; each way of choosing people stays on
  its own section.
- A test cycle whose reports migration 0095 removed says so instead of offering to publish; a published one can be
  archived from there. The opening page no longer says there that the reports were created.
- **Changed:** the test-fill buttons need `SURVEYS_TEST_FILL=1` (default off; the 360 ones exist in dev mode only, the
  pulse ones in test and dev mode; real mode refuses to start with it). A dev or test deployment that wants them must now set it.
- New: «Екрани учасника», a read-only preview of an ordinary participant's screens with made-up data, for cycle admins.
- New, off by default (`SURVEYS_ASSISTANT=1`): a person may connect their own AI assistant (MCP, read-only) to read the
  scores they already see. Scores only, never comments; only cycles that allow it at launch and are at the `full` report
  access level; every read of another person's report is logged with «Асистент» as the screen. See docs/assistant.md.
- Migration 0106 (additive). The cycle setup page has a new box when the setting is on; the account page a new section.
- A draft cycle can ask the outside AI for drafts of questions (role name, competencies, language only). Off by default,
  `SURVEYS_AI_QUESTIONS=1`; at most 20 requests a day. New migration 0108.
- New branding value `icon`: the browser-tab icon of a deployment (empty by default).

## v0.1.17 (2026-12-23)

Same features as v0.1.15; use this version instead of v0.1.15 and v0.1.16.

- Migration 0102 also tries again when another database adds the server-wide right first ("already exists"). Changed; for a
  database that already has it nothing is to be done.
- The tests of the opening service wait up to a minute for the cleanup on a busy server.
- `RELEASING.md`: the full suite runs on an empty server with a second message language, and a skipped test is a failure.

## v0.1.16 (2026-12-23)

Same features as v0.1.15; use this version instead.

- Setting up two databases on one PostgreSQL server at the same moment no longer fails in migration 0102 (changed; for a
  database that already has it nothing is to be done).
- The tests of the opening service allow for its retry of the cleanup on a busy server.
- Native form controls follow the dark theme.

## v0.1.15 (2026-12-23)

**Read before upgrading**

- Migrations 0087 to 0105: apply them before the new web app, relay, jobs and mail sender start.
- Finished 360 reports are now encrypted in the database (0095). Migration 0095 **deletes every existing test
  report** and refuses to run when reports of a real cycle exist. New keys are required: `SURVEYS_REPORT_KEY` (web app only) and
  `SURVEYS_REPORT_PUBLIC_KEY` (unlock worker, unlock service, aggregation).
- Off by default now: changing a score by hand (`SURVEYS_MANUAL_SCORES`, refused in real mode) and passing a report on by
  link (`SURVEYS_SHARE_LINKS`; give the mail sender the same value). Values and shares stored earlier are kept.
- A real cycle can no longer be launched with comments or open questions while outside AI is refused in real mode.

**Comments and AI**

- On real data a comment reaches a report only as rewritten by AI, never as written. If the AI service fails or the limits are
  too low, nothing is destroyed and the results can be opened again later.
- The rewrite has two steps and a check in code: the model lists the words that could give the author away, rewrites without
  them, and the program refuses a text that still has one (one retry, then the comment is hidden). The problem, its scale and
  the tone must stay. Self comments and managers' comments go the same way. See `docs/ai-rewrite-check.md`.
- A report says that some comments were hidden only in a cycle where enough reports have comments, without a number.
- Settings: model, providers, reasoning, zero data retention (on), parallel requests, limits (30,000 calls, 35,000,000
  tokens). In dev mode an outside service is used only with `SURVEYS_AI_PROVIDER=openrouter`.

**For people who answer**

- A half-filled form is saved on the device, encrypted, and removed after sending. The kept copy of a sent answer is encrypted
  the same way.
- A sent answer can be seen and changed until the deadline, in the browser it was sent from (0088).
- A form can be declined ("I cannot assess this person") until the deadline and taken back while the cycle is open (0094).
- An intro text, hints about short or personal comments, required questions, a notice and a mail when HR opens a form again.
- The self review and the managers' answers say before sending that they are not anonymous.
- A missing required answer is marked at the question; the forms can be opened and answered on a narrow screen.
- **Pulse: an answer to a wave with the open question is no longer refused.** Since 0.1.6 the browser sent the open question
  as one more score row, so the job rejected the whole answer while the person read that it was sent. An empty form now asks first.

**For administrators and HR**

- A second manager; both managers' scores are signed, and who opens a report is fixed at launch (0104).
- Adding a forgotten person after launch, with a higher threshold for the group (0087). Own groups of people (0103).
- Moving the deadline of a real cycle later, at most 180 days ahead (0091). A reminder schedule per cycle (0092). Reminders go
  only to people with an open form; they can also go to Teams (`SURVEYS_NOTIFY_TEAMS`, off).
- One sentence during a cycle that some groups may not get enough answers, at most once a day and never which (0105).
- A manager or a direct report by the directory can no longer be added as an anonymous colleague when that form is switched off.
  The number of forms no longer depends on the order in which groups are added.
- After a launch with key holders the pages say who has to announce the cycle code and whether it is done.
- HR sees who opened whose report and when. At most one reminder a day per person and cycle.
- Form templates, competencies, a form preview, a choice of review types, copying a cycle with its people, archive, a list of
  employees, a CSV of a whole cycle, a summary beside the heatmap.
- Chosen report blocks and their order; the access level also covers download and print.

**Reports**

- The heatmap shows competencies. A person who gave no score is shown as "no answer", not as a hidden group.
- Short question titles, average per competency, self against others, team average, comparison with the previous report,
  development tips by fixed rules, named radar axes, comments by author group.

**Security**

- Two rounds of internal review. Every opening of someone else's report is logged by the report's reference, the comparison
  and the team page included. One permit can no longer stop a cycle with unreadable versions; a person with several forms
  still can (`SECURITY.md`, item 15).
- The draft and the kept copy of an answer have keyed hashes as names in the browser storage. The launch page warns when a key
  holder is rated in the cycle. The line about hidden comments needs 5 reports with comments.
- Real results can be opened by a service with signed windows instead of an operator (`SURVEYS_UNLOCK_REAL`, off, not
  independently reviewed; 0102).
- A host can switch off the page "How anonymity is protected" (`trust_page=False`); screens no longer print module names.
- The whole engine has still not been reviewed by an independent expert.

## v0.1.14

- A launch takes seconds instead of minutes. The safe primes of the four signing keys come from the OpenSSL library on the
  server and the four keys are made at the same time. Key size and key rules are the same, and every prime is still checked
  in full by our own code. Without OpenSSL the slower search in Python is used, as before. No migration.

## v0.1.13

- The list of reviewers is fixed at launch. Before, the manager or an admin could still add a peer to a running
  cycle, which could open a group the report was to keep hidden. Now nobody can add or approve one, outside
  reviewers included, and the database refuses it too; an approved row cannot be removed, and an outside
  reviewer's invitation cannot get a new link or name after the draft (it can still be withdrawn). The screens
  say why and what to do instead: add everybody before launch.
- New migration 0085: apply it before the new app starts. Proposals still pending in a running cycle can no
  longer be approved.

## v0.1.12

- Export of a 360 report (CSV and print view): the audit row now says whose report was exported, by a random id of the
  report, not by a name or an address. New migration 0084 (`report.audit_ref`): apply it before the new app starts.
- A page whose scripts did not all load is loaded again at most three times, also when one script arrives and another keeps
  failing (the count started over after any one of them). A page that answered a form post is never reloaded by itself.
- The answer form and the pulse form can no longer be sent by the browser itself (`method="dialog"`): with or without the
  page's script, pressing Enter or a submit never puts the answers into the address or a request.

## v0.1.11 (2026-12-22)

- Answer form: after a send that did not finish, a reloaded page showed locked, empty fields, said the answer was encrypted,
  and the send button then sent a blank answer. The answer is never kept in the browser, so the fields now stay open and the
  page asks to fill them in again; the permit is the same and only one answer counts.
- Peers page: no «remove» button where removal is refused after the launch; «add» where the pick needs no approval; a direct
  link no longer names a running cycle to people outside it. The home page stops asking once three peers are proposed.
- A report corrected before its person ever read it no longer asks to acknowledge it «again».
- Calibration: «no change» on a published report, and a note when nothing was changed instead of «saved».

## v0.1.10 (2026-12-22)

- English interface. A UA/EN button next to the light/dark one switches every screen. The choice is kept in the account and
  follows the person to another browser; mail goes out in that language. Without a choice everything stays Ukrainian, and
  a guest's mail has both languages. What people typed (cycle names, questions, comments) is not translated.
- The peers page says which cycle is a draft and which is running. It no longer names a cycle to people who have nothing to
  do in it, or a draft whose peers the admin assigns.
- New stage «Вибір колег» between the draft and the launch. A draft is now seen by admins only; an admin opens peer choice
  when the people and the settings are ready, and can close it again. Where the admin picks the peers, people first see
  the cycle at launch. The setup's last step leads to it, the launch page says when it is not open, and the home page tells
  people that peer choice is open or that picks wait for their decision. No mail about it yet.
- After the launch people no longer propose peers for themselves; the manager or an admin still adds to a list.
- The peers page no longer shows the answer deadline as a deadline for choosing, nor an always-empty comment column.
- Results: an admin without the HR right gets the tab they may open, not a refusal; a cycle published one report at a time
  has a button that finishes the publication; a person without a report cannot be calibrated; statuses in the switcher.
- My team: the calibrated score (as on the report), «no report» for people who have none, each report's own cycle,
  a switch between cycles, and a link to add peers in the mode where the manager picks them.
- Progress: the status of each cycle, a note on a cancelled one, and a link to close a running one.
- A report corrected after its person acknowledged it asks for a new acknowledgement and says why.
- Setup: the cycle's status and a pending cancellation are shown, closing needs a tick, launch refuses a past deadline and
  says when there are no questions. Unlock: published cycles leave the list, pulse waves are marked, no button that cannot work.
- New migrations: 0082 (the saved language), 0083 (peer choice open).

## v0.1.9 (2026-12-22)

- Heatmap and 9-box: choose the cycle. The page always showed the latest fully published one, and changing the tab lost a
  cycle opened by link. The link from the results page opens the same cycle once it is fully published.
- The receipt check moved from the top of the own report to its end.
- The «publish the whole cycle» button counts only the reports that are not published yet.

## v0.1.8 (2026-12-22)

- Launching a cycle or a pulse wave no longer ends in a proxy's time-out page. Making the keys can take minutes; after 10
  seconds the launch goes on in the background, and the page says so and refreshes itself until it is done or tells why it failed.

## v0.1.7 (2026-12-22)

- An answer form whose script did not load could be submitted by the browser itself: nothing was sent, and the answers went
  into the page address, so into the server's request log. The send button now stays off until the script is ready.
- Library files are cached by the browser. Before, every visit to a form asked for about 40 files, enough to hit a proxy's
  request limit.
- A page whose scripts did not load says so and loads again by itself, up to 3 times, never over typed values.

## v0.1.6 (2026-12-22)

A whole test cycle runs from setup to published reports with no operator step. Participants and questions are chosen in
plain steps, a previous cycle can be copied, and a report can be passed to a named person. The protocol that blinds,
signs and encrypts answers is unchanged. None of this has had an independent review (see SECURITY.md).

360 cycles

- Participants: the whole company, a manager's branch, departments, named people or a pasted list; remove people from a
  draft; groups that will stay hidden are marked before launch.
- Questions step: three question types, errors in the row they belong to, questions from a previous cycle or a pasted list.
  Own wording per role, a short title and a hint; open questions without a score.
- Copy a cycle as a draft. Load and export a question set as text, CSV or JSON.
- Pass a published report to a named person: figures without comments, 90 days, can be withdrawn, audited. Only in cycles
  launched after this upgrade, because earlier respondents were not told about it. The reviewed person also sees ended accesses.
- AI themes: when at least 5 paraphrased comments exist, up to 4 short themes with counts.
- Launch is refused with no participants, and warns about people with fewer than 3 approved peers.

Test and dev run modes only

- Unlock service: results open without an operator, with one button for a cycle with test keys.
- Reviewers from outside the company, by invitation and a mailed one-time code. Each one raises the threshold of the peer
  group by one, so at least 3 answers always come from employees. The link's secret never reaches the server log, and a code
  works only in the browser that asked for it.
- Rename, move the deadline, delete a draft, cancel a cycle, close at the deadline.
- Fill in the forms of those who did not answer. A sample AI provider that makes no outside call.

Pulse

- One breakdown per wave: department, location or length of service. One optional open question, shown from 10 texts.
- Audience of a wave: the whole company, departments or named people. Invitations and reminders. HR can re-issue a lost
  ballot once. A test button fills in for those who did not answer (waves with system-held keys only).
- Two waves with different breakdowns over the same people do not launch within 30 days of each other, nor do two waves whose
  chosen people differ by only 1 to 4. The second rule has known gaps (see SECURITY.md).
- The mail queue forgets who was asked once the wave's list of people is destroyed.

Checking the form code

- `tools/verify_form.py` compares the scripts a server sends with the hash list of a release (docs/form-hashes).

Fixes

- In dev run mode the worker never calls a real AI provider, even if a key is set.
- Retention also covers the change journal, finished cancellation requests and the outside-reviewer counts.
- HR without a manager can approve proposals on their own list. With several open cycles the right one is picked.
- «Позначити виконаним» is offered only after a form was sent. A double click no longer creates two cycles.
- Refusals show a page with a plain sentence instead of raw JSON.

## v0.1.5 (2026-12-22)

Cycle types, questions by role, two more ways to choose peers, an export of a published report, pulse results by
department, and fixes from a full walk through the screens. Migrations 0064 to 0067. The protocol that blinds, signs and
encrypts answers is unchanged. None of this has had an independent review (see SECURITY.md).

360 cycles

- Cycle type: annual, half-year, quarterly or probation. Optional, shown in the cycle list, locked at launch.
- Questions by role: each question says who answers it (self, manager, peers, direct reports). The form shows a person
  only the questions of their role, and an answer to any other question rejects that submission. The report shows a dash
  where a group was not asked, and says that the groups' totals then cover different questions. Existing cycles keep all
  questions for all roles, and their reports do not change.
- Peer selection «Колег обирає керівник» (only the manager or an admin adds) and «Працівник пропонує, затверджує
  призначена людина» (one named person decides instead of the manager, never on their own list).
- Export of one published report: CSV and a print view. A person can always export their own report; anyone else only
  when the cycle's access level is «Перегляд, передавання й експорт». Every export is written to the audit log.

Pulse

- Results by department, off by default (`SURVEYS_PULSE_SEGMENTS=1`, test and dev only). A department shows from 5
  answers. If a figure would show that a whole department gave the same answer at one end, the wave has no breakdown.
  Limits: docs/pulse.md.

Fixes

- Launch is refused when the named peer approver has left the directory.
- CSV exports also neutralise a formula that starts after a separator inside a text.
- Cycle setup no longer drops typed but unsaved questions when a participant button is pressed.
- «Результати циклу» has a cycle switcher. «Обрати колег для оцінки» shows an empty page instead of an error when there
  is no open cycle.
- The launch, results, heatmap and unlock pages say what is true in each state, including the operator steps needed
  before results can be opened.
- Every right has a readable name on «Акаунт».

## v0.1.4 (2026-12-22)

Real 360 cycles with a verification code posted by the key holders, pulse / eNPS waves, test keys for test cycles,
and several 360 additions. Migrations 0049 to 0063: run them in order, as the database owner, after a backup (see
"Upgrading" in docs/operator-guide.md). The protocol that blinds, signs and encrypts 360 answers is unchanged; the
default signing key size in real mode changed (below). None of this has had an independent review (see SECURITY.md).

Real 360 cycles

- A 360 cycle can run for real: launch, close, unlock, calibration, publication and the receipt check. Launch needs
  real run mode and `SURVEYS_REAL_CYCLES=1` (default off). Every later step follows the stored `cycle.real_run`, so
  switching the setting off afterwards strands nothing.
- Launch refuses unless there are three different people as holders, each in the directory, with the key-holder
  right, an active verified key and no admin right; at least one question and one approved participant; outside AI
  off. The app checks this and the database checks it again at commit (the key's integrity code is checked by the app
  only).
- Verification code: each seated holder gets it on «Код циклу», computed in their browser. One holder posts one link
  for all staff, the others confirm, one presses «Код оголошено». The respondent's browser keeps the code from the
  link and the form checks it against the served keys. The app and its mail never give a real cycle's code. The
  launch mail and the reminders of a real cycle wait for «Код оголошено».
- `SURVEYS_ANNOUNCE_PLACE` (optional) says where the link is posted. Set it for the web app and the mail job.
- A real cycle whose holders appear gone is not destroyed automatically. An operator confirms it:
  `python -m veilback.jobs.lifecycle --abandon <cycle id> --operator <work email>`. Two leak reports still abandon a
  cycle automatically.

Behaviour changes

- A 360 launch in any mode offers only people who hold the key-holder right now.
- The default signing key size is 2048 bits in every mode (real mode was 4096). `SURVEYS_SIGNER_KEY_BITS` still
  overrides it.
- Launch generates the signing keys before it takes the cycle lock, so other cycle actions are not held up. The
  request still takes about a minute at 2048 bits (50 to 76 seconds measured on one PC): proxies need a longer read
  timeout.
- Pulse never runs in real mode. `SURVEYS_PULSE_REAL_LAUNCH=1` in real mode now refuses to start.
- A test or dev process refuses every action on a real cycle.

Migrations

- 0058: a lost pulse ballot response can be requested again with the same blinded message.
- 0059: `cycle.real_run`, the database check at launch, the «Код оголошено» record; a holder counts as gone by
  person, not by address.
- 0060: rows of a frozen list cannot move between cycles, a cycle is created as a draft, a 360 draft with rows
  cannot become a pulse wave.
- 0061: the view-as copy of the cycle table has every column again.
- 0062: an admin grant is also held back when the seated holder's address has changed.
- 0063: a holder key records the person who registered it, so a new person at a reused address is not offered it.

Security fixes

- 0060 and 0062 close guards that only the Python code covered, or that matched by address only.
- 9-box: a hidden cell can no longer be worked out from band totals or the total.
- Pulse: a wave on test keys says it has no anonymity; a launched wave shows a coarse issuance band, not an exact
  count; nominations ignore pulse waves; the ballot secrets survive a reload of the tab.
- A released report needs its reason inside the locked transaction.

Fixes

- The receipt list no longer fails on the web app's database connection.

After upgrading: if your deployment has facts to state on the trust page (who the key holders are, how key
fingerprints are announced, how long backups are kept), put them in the branding override
`templates/branding/trust_extra.html`; the engine no longer states them.

360 cycles

- Reviewer selection mode per cycle (0049): the employee proposes and the manager approves (default), or a cycle admin
  assigns the peers.
- Report access level per cycle (0050): «Лише перегляд у порталі», «Перегляд і передавання» (default) or «Перегляд,
  передавання й експорт». It only narrows what the manager and HR see. The answer form states it before the person
  answers. No share or export function exists yet.
- A cycle admin can add a directory person outside the generated set as a reviewer of one person.
- Recalibration after publication (0051): a released report can be corrected; it becomes a new version with a reason.
- 9-box (0052): HR sets each person's potential for a fully released cycle; the executive scope sees counts only.
- Results screens show no demo data. The old unlock demo screen is removed.

Pulse / eNPS (0053 to 0055; see docs/pulse.md)

- Series from a fixed catalogue, waves, anonymous answering, launch, close, unlock, results with trend and CSV export.
- Thresholds: a wave with fewer than 10 answers is destroyed unread.
- Real run mode never launches a wave.
- Retention class `pulse_results` (`SURVEYS_RETENTION_PULSE_RESULTS_DAYS`, default 1825).

Test keys (0057)

- With `SURVEYS_TEST_KEYS=1` (default off; test or dev run mode only) a TEST cycle or wave can be launched without
  key holders and unlocked by an admin. Such a cycle has **no anonymity**; its pages say so. See docs/test-mode.md.

Screens and operations

- Menu: the pulse screens are real entries; the heatmap entry also shows for HR. The greyed "coming soon" group and
  the unbuilt account, team and scope items are gone.
- «Система» shows only rows with a real source: database, package version, notification queue (0056) and the age of
  the directory and grants copies.
- A failed sign-in logs one line with a fixed reason class, never the address or a claim.
- Trust page: it can show the SHA-256 of the form scripts as your browser received them (not an independent check);
  statements about a particular deployment are removed.
- A pulse wave cannot be opened on the 360 setup and progress screens (404).
- Wording: the ballot is described as the partially blind RSA draft (not RFC 9474) on the ballot-state screen and in
  the README; the unlock page shows the real worker command `python -m veilback.jobs.unlock_worker`.

## v0.1.3 (2026-12-21)

Directory sync fix; no protocol or schema change.

- Directory: the source record id is read when the source sends it as a number (Zoho People sends `Zoho_ID` as an
  int). Before, every active person was dropped, the directory came out empty and the sync refused to run, so nobody
  could sign in. Falls back to `Record_ID` when `Zoho_ID` is missing. A boolean is never an id.

## v0.1.2 (2026-12-21)

Wording only; no protocol, schema or behaviour change.

- SECURITY.md: new known limitation 5, local browser traces (receipt data in local storage, history and cache show
  that a person took part, not what they answered).

- Trust page: the admin claim now states the real limits (key split three ways, two holders needed, but the web and
  aggregation processes hold the whole key in memory for a moment; a host admin with memory, debugger or dump access
  could read answers). The ballot is named as the partially blind RSA draft, not RFC 9474, and as not independently
  reviewed. Local browser traces are listed.
- Receipt check: the text no longer says "your answer is saved". It says the permit was counted at aggregation, that
  this does not prove the answer was counted (receipts also exist for rejected or replaced answers), and that a lost
  batch is possible and counted.
- `retention_purge` docstring: each class commits separately; on the raw-leftover alert (exit 3) the other classes are
  already purged and only the raw rows were not deleted.

## v0.1.1

Migrations 0045 to 0048 (run them in order; all additive).

- Unlock worker: a busy cycle-transition lock (lock_not_available / 55P03) no longer refuses the window or ends the worker; the pass rolls back, leaves the window and shares untouched and retries on the next poll.
- Access revocation: the directory and grant copies record when they last synced successfully (`sync_status`).
  A copy older than `SURVEYS_SYNC_MAX_AGE_SECONDS` (default one day) stops granting access. View-as exists only
  with `SURVEYS_ALLOW_IMPERSONATION=1`.
- One run mode: `SURVEYS_RUN_MODE` = `real` | `test` | `dev` (unset = real). `SURVEYS_TEST_MODE=1` and
  `SURVEYS_DEV_TEST_LAUNCH=1` still work as aliases; contradictory settings refuse to start. The aggregation and
  unlock jobs read the same mode.
- Stable identity: people are keyed by a person key kept in `person_source`, so a changed or reused e-mail
  address no longer hands one person's grants or sign-in marker to another. Addresses that cannot be given to
  one person are listed on the mismatch list.
- State integrity: every connection checks `SURVEYS_EXPECTED_DB` against `current_database()` and refuses
  otherwise; every cycle status change takes one shared advisory lock (key 715360101), so a backup guard that
  holds the same lock serializes with launch, close, abandon, release and aggregation.
- Key holders: a holder proves possession of the private key when registering it (proof of possession).
- Retention: `python -m veilback.jobs.retention_purge` deletes released reports, receipts, audit rows,
  participation and re-issue records, and stale sign-in markers after configurable periods (daily is plenty;
  `--dry-run`, `--after-restore`). It runs as its own least-privilege role `surveys_retention` and reports raw
  answers that outlived aggregation (exit code 3) without deleting them.
- Free text is a per-cycle option (off by default, locked at launch). With it off the answer form shows no
  comment fields and aggregation rejects answers that carry comment text; the aggregation job now reads the
  setting.
- Receipt check wording no longer says an answer was "counted"; it says the answer was stored and was in the set
  the count read.
- Signing key size is `SURVEYS_SIGNER_KEY_BITS` (default 4096 in real mode, 2048 in test and dev). Pure-Python
  generation is slow: measured on a developer laptop, one 3072-bit key took 36 to 69 s and two 4096-bit keys took
  150 s and 380 s; a launch makes four keys (one per role). The launch screen generates them inside
  the request, so only test and dev launches use it; a real-mode deployment should set the size on purpose and
  allow for the launch time.
- Dependency: `cryptography` >= 47. Security notes refreshed (see SECURITY.md).

## v0.1.0 (2026-12-18)

First public release: protocol core, migrations, jobs, web app, vendored browser crypto bundle.
