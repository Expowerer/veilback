# Changelog

## Unreleased

- **0.1.15: comments are rewritten in two steps with a check in code.** The model first lists the words that could give
  the author away, the scale and the tone, then rewrites; the application checks the text (no listed word by stem, no
  first person, no "author" or "feedback", no number or Latin word outside the scale, at most 300 characters), asks once
  more and then hides the comment. So a comment takes 2 to 3 requests: default caps are now 30,000 calls and
  35,000,000 tokens, and 16 comments run at once. New settings `SURVEYS_AI_PARALLEL` and `SURVEYS_OPENROUTER_ZDR`
  (on by default). It replaces the single instruction and its hide marker.
- The draft and the kept copy of an answer are stored under keyed hashes, so their names no longer show the cycle, the
  role or the rated person, and the stored ballot no longer holds them in clear. Entries of earlier versions are
  converted at the next visit. The form script, `shell.js` and `signin_ballot.js` changed: regenerate the hash list.
- The launch page warns, without refusing, when a chosen key holder is rated in the cycle.
- A person cannot get a second plain “manager” row (a copy of a cycle keeps one); a draft that has two cannot be
  launched until one is made the second manager.
- The line about hidden comments appears only when at least 5 reports of the cycle have comments.
- Signed windows, stricter (before first release; migration 0102 changed): while a service key is registered the holder
  page has no typed code, and an unsigned or wrongly signed window is shown as not trusted; the browser refuses a signed
  window that is not the open one the page shows. The pinned fingerprint moved to its own script `service_pin.js`, so
  `holder_key.js` uses no browser storage (hash list: one new script). `VACUUM` reports are read in English; an
  unreadable report marks nothing.
- **AI rewrite for large cycles.** New instruction for the model; an unusable answer (too long, the instruction's
  markers, thinking aloud) hides that comment. Up to 12 requests at once, 4 retries of a passing fault. The job
  counts the comments first and stops, destroying nothing, when a cap cannot cover them; default caps are now
  12,000 calls and 15,000,000 tokens. On real data a failing service rolls the run back. New settings
  `SURVEYS_OPENROUTER_PROVIDERS` (default `anthropic`) and `SURVEYS_OPENROUTER_REASONING`; requests now ask for
  zero data retention. `SURVEYS_AI_PROVIDER=openrouter` lets dev mode use the key (web and jobs). The form says
  when comments go to an outside AI.
- **A comment as written is never shown.** On real data a comment reaches a report only when the AI rewrite
  produced it; with AI off the report has no comments. A real cycle with free text or open questions cannot be
  launched while rewriting is not available for real cycles, and the setup and launch pages say so.
- **AI rewrite: a comment that cannot be made safe is hidden.** The model answers a fixed marker and the comment is
  not shown, neither rewritten nor quoted. In cycles with at least 5 reports the reports then say that some comments
  of the cycle were hidden, without any number.
- With AI rewrite on, the self review and a single manager's comment are now sent and rewritten like all other
  comments (before, real data lost them).
- A deployment can switch off the page «Як захищена анонімність»: branding setting `trust_page=False` makes
  `/app/trust` answer 404 and removes every link to it. On by default. With it off, the app no longer shows the
  published counts, the script hashes or how to verify the form.
- Screens no longer print server commands with the engine's module name (real-cycle abandon note, unlock page):
  they point to the operator guide and show the cycle or window number.
- **Scores are no longer changed by hand by default.** Calibration is off unless `SURVEYS_MANUAL_SCORES=1`: no
  inputs or hints, and the save request is refused. Real mode refuses to start with the variable, and a real cycle
  never accepts a changed score. A value stored earlier stays in use and is now marked in the team
  list and the 9-box too. Test and dev only.
- The AI comment rewrite is told to keep the problem, its scale and the tone, to add nothing and to generalise a topic
  that points to one person. A manual check list is in `docs/ai-rewrite-check.md`.
- The screens for choosing colleagues and the launch page advise inviting at least 5 people per anonymous group.
- Fixes: a declined form marked done no longer keeps the mark; a person added after launch to a cycle without self
  forms gets no self form; a warning on the report blocks and launch pages when comments are switched off but the form
  asks for them; the whole-cycle CSV button is hidden while viewing as another person; saving a form template twice by
  a double click succeeds; the manager preview says «if you are the only assigned manager»; corrected texts on copying
  a cycle, block order in the CSV, kept browser copies, people who left and adding people after launch.
- A half-filled 360 form is saved as a draft on the device and is there after a reload or the next day, until it is
  sent, declined, the deadline passes, the cycle stops being open or the questions change. It is encrypted and never
  leaves the browser. The copy of a sent answer is now encrypted the same way; a plain copy from an earlier version is
  converted at the next visit. Staff only: not for outside reviewers, pulse surveys or «view as». No migration. The form
  script changed: the hash list must be regenerated.
- **Report links are now off by default.** Passing a published report to another person works only with
  `SURVEYS_SHARE_LINKS=1` (set it for the web app and the mail sender). Without it earlier links do not open; they are
  kept and work again if the setting is turned on.
- The progress page of an open cycle tells HR, in one sentence with no group, person or number, that some groups may not
  have enough answers for a report. Checked once a day after 09:00 Kyiv by the mail sender job, which must therefore run
  even with mail off. New migration 0105: apply it before the new app and the sender start.
- Release 0.1.15: a person may have a **second manager**, set in the draft. Both answer as managers; their scores are
  signed (named on the report), never hidden by the threshold, and each counts once in the overall average. Which managers
  open a report is chosen before launch and fixed for every new cycle (default: the manager only): HR can no longer name
  another one afterwards, and the form, the launch mail and the colleague page say who opens it. The form script changed:
  the hash list must be regenerated. New migration 0104: apply it before the new app, the relay, the jobs and the mail
  sender start (apply 0101 and 0103 first).
- Own groups of people («Групи»): save a named list once and add it to a draft cycle on step 3, with a count of who is
  selected and who is missing; «all managers» is offered ready-made. The members are copied at that moment and give no
  rights. New migration 0103: apply it before the new app starts.
- Reminders can also go to Teams: `SURVEYS_NOTIFY_TEAMS=1` (off by default) adds `"channels": ["mail", "teams"]` to
  the two reminders handed to your notifier, with the same recipients, text and link. The engine sends nothing to Teams
  itself and needs no new secret: your notifier or workflow must handle the key (operator guide, «Reminders in Teams»).
- The questions of a cycle can be saved as a named form template, and a new draft can be started from one («Шаблони
  форм»). A template holds the questions only. New migration 0097: apply it before the new app starts.
- Before sending, the answer form marks a comment that is very short, has no example, or describes the person instead
  of what they did. The check is plain rules in the browser: nothing is sent or stored, and a second press sends the
  text as it is. The form script changed: the hash list must be regenerated.
- HR can download one CSV of a whole published cycle (figures only, needs the export access level, audited). New
  migration 0101: apply it before the new app starts.
- A summary tab next to the heatmap, made by rules from the heatmap's figures: participation, strong and weak
  competencies, differences between departments.
- Calibration hints for HR: each manager's average next to the company average. No score changes by itself. They are
  off by default, together with calibration (`SURVEYS_MANUAL_SCORES`).
- The page where peers are proposed shows the person which of their own proposals were rejected, and whether by the
  manager or by HR (an administrator). No name and no reason. Proposals removed before this version are not listed.
- When HR opens a form again, its owner sees a notice on the home page and gets one mail. HR's screen looks the same
  as before, the mail is not audited or counted, and it leaves no row once sent. Not for outside reviewers. New
  migration 0098: apply it before the new app and the mail sender start.
- The report access level now also covers downloading and printing, for the reviewed person too: CSV, print view and the
  print button exist only at «View, share and export». Below it the page hides itself from the browser's print (a
  deterrent, not a lock). The default level is «View and share», so by default nobody can download a report.
- The radar of a 360 report names its axes (the competencies when the form has three or more, else the questions) and
  draws one more line, «Others combined», which is the average column of the table.
- A 360 report compares the average column with the person's previous published report: question by question (same
  text) and per competency, only where both show a figure, and only for a reader who may open that earlier report.
- A 360 report gives development tips for the two lowest topics: two or three actions and a sign that they work. Fixed
  rules over the figures shown in the report; no AI, no comments. They cannot be edited.
- The administrator chooses which blocks the report of a cycle shows and in which order (link in step settings of the
  builder). The score table always stays. New migration 0100: apply it before the new app starts.
- **Real results can be opened without a server operator** (off by default, not independently reviewed). The unlock
  service signs each window key with its own signing key; holders save its fingerprint from outside the application and
  their browser sends nothing without a valid signature. It reshuffles, runs `VACUUM FULL` before serving, alarms the admin
  on the opening page, and mails the holders and the admin when a window opens. New migration 0102: apply it before the new
  app, the mail sender and the unlock service start. The holder scripts changed (`holder_key.js`, `unlock.js`).
  See [docs/operator-guide.md](docs/operator-guide.md#real-windows-without-an-operator).
- With AI rewriting on, a real run in which a comment could not be rewritten now stops and changes nothing (the comment
  used to be dropped for good). Open a new window to retry.
- A reviewer can decline one form («I cannot assess this person») after a confirmation, until the deadline, and take
  it back while the cycle runs, also after the deadline. It ends the reminders for that form. Nobody else is shown it,
  progress and thresholds treat it as not filled in, and the mark is erased when the cycle closes. Not for the self
  review or an outside reviewer. New migration 0094: apply it before the new app starts.
- Each cycle has its own reminder schedule (step 4 of the builder): days before the deadline, 0 is the deadline day.
  The default is the old one, two days and one day before. A reminder now names the deadline and links to the reader's
  own list of forms. New migration 0092: apply it before the new app and the mail sender start.
- Fixed: the «your report is available» mail is no longer sent about a person who has left, and goes to the person's
  current address, never to a new owner of an old one.
- A question can name its competency (step 2 of the builder). The form, the preview and the 360 report group by it; the
  report and the CSV add one row per competency: the mean of the figures shown in its rows, column by column. Hidden
  figures never enter it, so it says nothing the rows do not.
- A question can be required: a score or "cannot rate" for a scored one, words for an open one; a comment box beside a
  score stays optional. The browser checks it before encryption. The server cannot read an answer and does not check it.
- The report and the CSV have a column with the self score minus the others' average, only where both are shown (for a
  competency and the total: only when both come from the same questions).
- JSON and CSV question files carry `competency` and `required`; older files load as before. New migration 0093: apply it
  before the new app starts. The form script changed.
- A draft that is not a real run can be deleted in every run mode, real mode included.
- The deadline of a launched real cycle can be moved later (not before tomorrow) with the cycle's name typed; audited.
  New migration 0091: apply it before the new app starts.
- A browser's kept copy of a sent answer follows a moved deadline: before dropping a copy whose date has passed, the
  page asks the server for the current date. The form script changed: the hash list must be regenerated.
- Step 3 of the builder chooses which forms are created: self review, manager, direct reports.
- A copy «with people» now takes the rows as they are (hand-changed managers and removed rows kept) instead of making
  them anew from the directory, and names everyone who is left out.
- Finished 360 reports are encrypted in the database: the report, the calibrated score, its reason and the 9-box
  potential. The key stays outside the database ([operator guide](docs/operator-guide.md#report-key)). New settings
  `SURVEYS_REPORT_KEY` (web app) and `SURVEYS_REPORT_PUBLIC_KEY` (jobs). Migration 0095 **deletes all existing test
  reports** and refuses to run if a real cycle has one. The 9-box audit row no longer holds the old and new value.
- Every opening of someone else's report is written to the audit journal by the report's reference, never a name
  (migration 0096). A repeat within 10 minutes counts once.
- Further unreadable versions of one changed answer count once per permit at most: one permit can no longer stop a cycle
  or inflate the published numbers (migration 0088). A person with several forms still can stop it ([SECURITY.md](SECURITY.md)
  item 15).
- After a second security review. The CSV and the print view of a 360 report carry the comparison with an earlier cycle
  only if that cycle also allows export. Showing the comparison writes its own row in the view log for the earlier
  report. The team page logs a renamed person's report, and a view-log row that cannot be written now fails the page.
  Under «view as» the «cannot assess» confirm address answers 404, and the view log leaves the viewed address out when
  the report is about that person.
- The later deadline of a real cycle can be at most 180 days ahead, and the web database role can change it only
  through that function (migration 0091).
- Members of own groups who have left the company are removed by the retention purge (class `directory`).
- The kept copy of a sent answer is removed at the next portal visit once its cycle is no longer open for the person,
  and follows a moved deadline.
- A change the relay did not take is shown as not confirmed. Saving a change no longer asks the web server for the keys.
- The mail sender prints no number that includes a reminder.
- 360 report: a question shows its short title (or its first words); the full text opens on a click, and the print view
  has it in full.
- 360 report: a new column «Team average» compares each average with the other people of the same department in the
  cycle. No figure with fewer than 3 others, or when the reader could subtract it down to one or two people.
- 360 report: comments can be listed by competency or by who wrote them. Empty answers and groups with too few answers
  are no longer shown as blank blocks among the comments or in the CSV; the score table still says which are hidden.
  An open question with nothing to show keeps one line saying so, the same whether nobody answered or too few did.
- A cycle can carry an intro text (step 1 of the builder): purpose, instructions, how the feedback is used. The
  reviewer reads it above the first question, paragraphs kept. It is copied with the cycle and cannot change after
  launch. New migration 0089: apply it before the new app starts.
- Step 2 of the builder has a read-only form preview with a role switch (self, manager, peers, direct reports): intro,
  questions, scale and comment boxes as a reviewer sees them. No script and no send; nothing typed there is stored.
- New page «Співробітники» for surveys_admin and surveys_hr: the directory copy (name, email, department, manager),
  the time of its last refresh and the mismatch list. Read only.
- A person who is no longer in the directory is marked on the progress page, and their published reports are now
  readable by HR only: the manager loses access also to a report published before they left.
- The launch page also names, in full, the people with no manager among their reviewers and the people with fewer than
  5 reviewers besides themselves, with how many are missing. Warnings only; the launch is not blocked.
- In a launched cycle where an administrator chooses the colleagues, the colleague page now says so to its
  participants and managers, not only that there is no cycle. A draft is still not named to anybody.
- A published or cancelled cycle can be archived and restored: it leaves the main list and sits in «Архів»; its reports stay
  readable and nothing is deleted. The cycle list has a filter by type.
- The self review and the answer of an only manager say before sending that they are not anonymous; their button reads
  "Send". The admin's form preview shows the same notes and button text.
- The add-people page shows, before confirming, how many reviewers the group has, how many answers it will need, and
  warns when that is more than the group will have.
- A person who leaves after publication is shown as no longer with the company (report, report list, 9-box). The team
  page finds reports by person, so a reused address shows nothing of its previous owner.
- The team column is left out when there is no department or no figure at all. The calibration date is Kyiv time.
- Texts that said nobody can be added after launch now name the exception (an admin, until the deadline).
- A guest account or an account of another organisation is told to use the work account or contact HR.
- The acknowledge button says that acknowledging is not agreeing; the publication list shows the date.
- The heatmap has a colour legend and the 9-box prints the result thresholds.
- The calibration table shows HR who last changed a person's calibration and when (kept from this version on).
- New optional settings `SURVEYS_SUPPORT_CONTACT` and `SURVEYS_SUPPORT_RESPONSE`: a support line in the menu and on
  error pages.
- People can be added to a launched 360 cycle, until the deadline, by an admin, with a typed confirmation
  («Додати людей»). A new person comes with their whole set of reviewers in one step. A person already in the cycle gets
  one reviewer at a time, and the group they join then needs one more answer to be shown, so adding people cannot open a
  hidden group. A manager is added only where there is none. New people get the usual invitation mail. The database does
  the checks and writes one audit row per step; the web role still cannot insert reviewers itself.
- Reminders (manual and before the deadline) now go only to people who still have an open form, and say how many of their
  own forms are left. They write no recipient count to the audit journal.
- New migration 0087: apply it before the new app, the aggregation job and the mail sender start.
- A sent 360 answer can be seen and changed until the deadline, in the browser it was sent from. The form keeps a copy
  there unless the person unticks it (for a shared computer), and «Видалити копію з цього пристрою» removes it. Only the
  last version counts. Nothing in the database or the screens says whose answer changed: a change is one more encrypted
  record, sent the same way as the first one, and no new permit is issued, so thresholds stay as they are. See the limits
  in SECURITY.md. Answers sent by 0.1.14 or earlier cannot be changed; guests and pulse waves are unchanged.
  Migration 0088. The form script changed. Do not go back to an earlier version while a cycle with changed answers is
  open: it cannot read them.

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
