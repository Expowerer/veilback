# Changelog

## v0.1.24 (2026-12-31)

No new migrations and no new settings: stop nothing, install and restart. Found by using every page as each role.

- «Обрати колег для оцінки» no longer opens the window «Додати колег» by itself; it opens when the button is pressed.
- A form keeps a score chosen just before the page is left: a choice is saved at once, typed text after a shorter pause.
- «Моя участь» sends a person to HR only for a form that was started and not sent; sent forms are simply named as sent.
- «Зміни після запуску»: where nobody else can confirm a removal, the page says so and offers no request.
- HR outside the HR list of a cycle is asked before «Відкрити працівникам усі перевірені» also when nothing is checked:
  the question no longer tells whether a checked report waits.
- After the reports were opened, the line that checking is over is no longer a warning.
- On a phone the total score of a report stays inside its box.

## v0.1.23 (2026-12-30)

**Before upgrading:** back up the database. Stop the scheduled jobs (the notification sender first: the old one fails
once the migrations are in) and keep them stopped until the new version is installed. Look at the drafts of real
cycles: a draft with two key holders from HR is now refused at launch. Going back to an earlier version is not supported: older code on an upgraded database shows again the reports that HR or an administrator closed. To go back, restore the database backup made before the upgrade together with the old code.
The new web app and jobs refuse to start on a database that lacks one of their migrations (a newer database is
accepted). Then apply the new migrations 0260, 0270, 0271, 0280, 0285, 0290, 0295, 0296, 0300, 0305, 0310, 0311,
0312, 0315, 0320, 0321, 0325, 0326, 0328, 0330, 0333, 0334, 0340 and 0350, then start the new services. Who is to administer pulse
waves needs the new right `surveys_pulse` from the grants source (whoever holds `surveys_admin` at the upgrade keeps
both). For job titles the directory source supplies `Designation`. The team report of managers is on for new cycles
unless `SURVEYS_TEAM_REPORTS=0`. To turn on any of the new rule switches for a real cycle, give one person the right
`surveys_security`; comment summaries of a real cycle also need `SURVEYS_OPENROUTER_API_KEY` for the job that opens the
reports.

- New rule switches, on «Система» → «Правила анонімності», all off by default, fixed for a cycle at its launch; a real
  cycle also needs the confirmation of the security owner. Migration 0325.
- Switch «Коментарі підсумком»: a real cycle may collect comments; its report shows one AI summary per competency and
  the manager's comment as written, signed. Switch «Порівняння з оригіналами» (pilot): the originals behind the summaries
  are kept without names until a date chosen in the draft, and named readers compare them with the summaries. New
  migrations 0333 and 0334.
- New, both off by default (switches «Файли» and «Повний звіт для HR»): CSV and print of what the reader sees, also
  several reports in one file; HR reads the comment summaries of a report its person opened to them. Migration 0330.
- Switch «Changes after launch» (off by default): until the deadline a colleague can be taken off a launched list or a
  wrong form cancelled, with a reason, asked by one person and confirmed by the reviewee's manager or HR. The answer on
  screen and in the journal is the same whether the form had been answered; a sent answer stays counted. A confirmed
  removal can be taken back until the deadline, again by two people. New migration 0328.
- **New:** a running real cycle started by mistake can be stopped for good: HR of its list asks, another of that list or
  the security owner confirms, the answers are destroyed unread. HR of the list may then copy it. New migration 0350;
  without the unlock service and the unlock worker, schedule `lifecycle --cancellations`.
- The originals of the pilot comparison can never be read by anybody with the HR right or anybody who took part.
- The launch page and the anonymity page say that at most one key holder of a real cycle may be from HR.
- New rule switch «Малі групи» (off by default): scores of groups with one or two answers are shown and counted,
  comments are not; everybody is told before answering. A group from which a form was cancelled after the launch keeps
  the ordinary threshold of 3. Migration 0326.
- **Changed:** the person a report is about no longer sees the median of the department on it (screen, print, file).
- **Changed:** the team report of managers is on for new cycles and for drafts prepared before the upgrade (such a
  draft also gets the HR link to the 1-2-1 summary and the 3-day reminder without anyone choosing); `SURVEYS_TEAM_REPORTS=0` turns it off,
  `1` also offers it for earlier cycles. New migration 0315.
- New in the team report: an introduction text (HR or the administrator of the cycle), a table by type of review, people
  sorted by total, colours within one column, a note about empty cells.

- **Changed:** the repeated reminder to a manager after a low score starts at an average of 3.0 or lower (was: below 3.0)
  and goes every 3 working days or once a week, chosen in the draft; a cycle already launched stays weekly. Migration 0320.
- **Changed:** the letter about few filled forms goes only to a manager whose own team sent 40% of its forms or fewer, not
  to every manager. Teams of fewer than 5 people get none. Migration 0321.
- HR closes one published report with a reason and opens it again; every step is logged. While closed nobody reads it.
- «Повідомити про проблему» on the report page mails the support address of `SURVEYS_SUPPORT_CONTACT`.
- **Changed**, cycles with the current rules: the HR list of a cycle sees which reports have a topic of 3.0 or lower, that
  recommendations were written (date, no text) and the link to the 1-2-1 summary.
- While one report is closed, summaries by department keep counting it: its scores cannot be worked out by subtraction.
- HR sees the link to the 1-2-1 summary in cycles launched after the upgrade; managers of earlier ones were told otherwise.
  New migration 0312.
- **New**, for cycles with the current rules: a person can open their own report to one HR person of the cycle's HR list or
  to their direct manager, for a limited time, and take it back. New migration 0300.
- **New**, two cycle settings, off by default and fixed at launch: recommendations in the report that the direct manager
  confirms, and a weekly reminder to that manager after a low score. New migrations 0295 and 0296.
- **New:** competencies with descriptions and a library of materials with links (migration 0290).
- **New:** colleagues can be added to a launched list until the deadline, after an approval (migration 0260); who is
  reviewed can be chosen by role, several colleagues at once.
- **Changed:** Pulse is administered by its own right (migration 0285).
- **Changed:** archiving, closing the access to reports and deleting are three separate actions; a cycle in the archive at
  the upgrade stays closed. New cycles are listed first. New migrations 0270 and 0271.
- **Changed:** how forms are sent is one setting of the installation, on «Система», for an administrator who also holds
  `surveys_scores` (migration 0305).
- **Changed:** setup pages save once, a launch checklist ends in one approval; the tabs are Questions, People, Settings; one
  word and colour per status; after a save the person stays in place.
- **Changed:** the report starts with the summary; texts for employees, managers, HR and key holders are in plain words.
- **Changed:** empty comments («все ок») are left out of reports; a job title is shown on the employees page (migration
  0280).
- **Changed:** in test and dev mode the everyday pages carry the short sign «тестовий режим»; «тест · аудит безпеки ще не
  пройдено» stands on the page about anonymity, which also says the small-group rule in one plain sentence.
- **Fixed:** «Мій звіт» lists only the reader's own reports.

## v0.1.22 (2026-12-26)

The service is the same as v0.1.21; only tests changed. Three tests of v0.1.21 failed with an older framework version or on a
database server that asks every login for a password; they check the same rules there now.

## v0.1.21 (2026-12-26)

**Before upgrading:** if a cycle with comment summaries is running, make sure that the unlock service has its AI key (see below).

- **Fixed:** an HR right whose address is not in the directory stopped the launch of every new cycle. It counts for nobody now.
- **Changed (privacy):** the addresses of reports (page, print view, CSV, forms) hold a random key instead of the person's
  e-mail, a different one in every cycle. An old address leads on only for somebody who may open that report. New migration 0250.
- **Changed (privacy)**, for cycles with the current rules: after the opening only the cycle's HR list sees the state of a
  report by name, "No report" included. Other HR and administrators read one text for everybody; HR outside the list marks
  and opens all reports together, not one by name.
- Security: the rule "only your own cycles" and the form token check read a form whatever the letter case of its content type.
- Security: nobody corrects their own manager on the employees page or undoes such a correction, and nobody approves their own
  list of colleagues while the directory or the cycle names a manager for them. Also for cycles already launched.
- Security: approving a list or a colleague no longer tells whether a person is reviewed; people outside a cycle get "not found".
- **Changed:** without an AI key the reports of a cycle with comment summaries are not opened, and nothing is destroyed; the
  opening can be repeated once a key is set. Such a cycle is not launched while the unlock service reports that it has no key.
- Directory sync: when the rights cannot be read, the new directory copy stays, so people who left lose access.
- Length of service: a joining date written as DD-MM-YYYY is read; before, such a source gave nobody a length of service.
- The colleagues page no longer asks people who are not reviewed to choose colleagues, and after the launch promises only what
  the reader can do. "My team" is in the menu only when its page has something to show.
- The page of a pulse wave answered while acting as another person carries the mark.
- Texts: the trial's check step, the next action while a launch is running, one warning about a short list of colleagues, the
  1-2-1 that no recipient holds, who gets the report on the form; the reports tab says that a person whose list nobody approved
  has no report, with names for the HR list only. Outside that list no page gives the number of reports not opened yet, and
  the page for checking says what cannot be undone and who checks one's own report; an administrator reads who approves
  their own list; checked reports that wait to be opened are the next action.
- New migrations 0240, 0241, 0242 and 0250.

## v0.1.20 (2026-12-25)

- **Fixed** after a browser test of this version:
  - «My team» says one thing for every report that cannot be opened now; the menu is the same on every page; after
    the deadline no page asks to answer, to remind or to add people; another administrator's draft is not found, for
    HR too; the number of forms no longer drops at the launch while lists of colleagues wait.
  - A copy of a cycle takes the people anew: the directory of today, ready forms, the peers of last time proposed;
    managers set by hand in that cycle stay, and one that cannot be kept is named.
  - Every report opened after the last 1-2-1 letter is announced; a second manager who receives a report gets the letter
    about it; one reason is named for each manager set by hand.
  - Administrator pages: recipients are chosen before the approval; one rule says whether the cycle can be launched; an
    open question that no form would show blocks the launch; refusals and expired forms are normal pages; a page of
    another administrator's cycle is not found; opening reports to people is confirmed on its own page.
  - Forms and reports: the deadline is named as the end of answering; a sent answer is not shown as an empty form; the
    search of the support page sends the address in the request body, not in the page address; reasons for missing
    figures are readable on the page; «hidden» is explained only when a report has a hidden figure.
  - An outside reviewer can sign out, and the sign-in pages offer it. The home page says that the deadline has passed.
    The launch letter names the deadline.

- A person added to the directory by hand has the manager the administrator wrote. Where the entry is by an administrator
  of the cycle, or by the manager themself, the launch card and the approver's letter name that manager as set by hand.
- **An administrator sees only their own cycles** (migration 0207). The creator adds others; a cycle whose creator
  left is taken over; cycles made before stay visible to every administrator until somebody takes them over. The
  reminder-day letter goes to the administrators of the cycle.
- New, **off by default** (`SURVEYS_TRIAL=1` switches it on): «Спробувати на собі», a trial cycle in which a cycle
  administrator goes through every step alone with made-up people. It is seen only by them, sends no letter, enters no
  figure and is removed after 14 days or by a button. New migrations 0231 and 0232.
- **The weights and levels of the scores need a separate right**, `surveys_scores`, beside the administrator right.
  The upgrade grants it to nobody: grant it before the next change of the values.

- **Changed**, for cycles launched from this version on: reviewers are told how scores are counted before they answer (a
  folded block in the form, one sentence in the launch letter); the department median on a report needs 4 other people;
  the department map shows no number of reports per department; the page for adding people says that the report about a
  person added later goes to that person only, and no manager added later receives it; the letters about waiting lists say
  that no form about the person goes out; the 1-2-1 belongs to a manager who can sign in (the second one only without a
  direct one), and HR sees when there is none. The results tab no longer names the older report settings there.
- **Changed**: the letter to managers about few forms is judged for the whole cycle (a figure of one team would point at
  persons) and is part of the one letter a person gets on a day; the progress page says so. The deadline field is no longer
  called optional.

Includes the changes prepared for 0.1.19, which was never published.

- **Changed**, for cycles launched from this version on: who sees a report is chosen before the launch. HR sees scores
  only if listed for the cycle; checking is a technical step without scores, description or a CSV; recipients are chosen
  per person and get the report when the person does; reports of HR and other protected people go to them and their direct
  manager only. This replaces the HR reading described below. New migrations 0191 to 0194.
- **Changed**, for cycles launched from this version on: who approves the access choice neither fills it in nor launches;
  a later change of lists or managers clears the approval. Nobody writes themself in as the manager of somebody already in
  the directory; a manager who receives a report and differs from the directory, and one an administrator of the cycle set
  by hand on «Співробітники», are named on the launch card and in the approver's letter. The choice «managers read first»
  is removed.
- **Changed**: no step taken while acting as another person sends a letter; the reminders of the daily run go on as usual.
- A closed cycle whose reports are not all open cannot be archived, and the refusal says how many wait.
- New for testing: «Діяти як…» [Act as]. In test or dev mode a listed admin acts as another person, with writes, so one
  person can walk a whole cycle. Own settings `SURVEYS_ACT_AS`, `SURVEYS_ACT_AS_ADMINS`, `SURVEYS_ACT_AS_SECONDS`, off by
  default; refused in real mode and for good on a database where a cycle was launched as real. No key-holder actions,
  rights, sign-in, assistant or hand-sent mail. A red bar on every page, a journal line for every action, a permanent
  mark on the cycle ([docs/test-mode.md](docs/test-mode.md)). New migration 0216.
- **Changed**, for cycles launched from this version on: scores are exact to the end, only the shown figure is rounded;
  group figures carry the level word; only a self review left says «not enough data». No list of people by score; HR
  staff are in no summary; the department map needs 4 people; the CSV of the cycle is replaced by an anonymous summary;
  a team figure needs 4 published reports; an assistant answers only about the own report. New migration 0200.
- **Changed**, for every cycle: the team report is off unless `SURVEYS_TEAM_REPORTS=1`.
- New: in cycles launched from now on, comments are shown only as one AI summary per competency, made when at least three
  different peers or direct reports wrote; no single comment and no signed manager comment. Off with free text. HR on the
  list of the cycle reads the summaries only if chosen before the launch, never for a protected report. New migration 0210.

- Real windows with the unlock service: a writing transaction in another database of the same PostgreSQL server no longer
  delays the window key. The service runs a plain `VACUUM` before `VACUUM FULL`; the check that no old row version stays
  is the same.
- **Changed**, for cycles launched from this version on: HR reads every finished report first, may add a general
  description, and marks it as checked; then the managers see it; HR opens checked reports to the people, one or all.
  Nobody checks the report about themselves. Reports with a topic score of 3.0 or lower are highlighted and marked one by
  one. The cycle is «published» only when every report is open. Cycles launched earlier keep one publication for the person
  and the manager. New migration 0120.
- New: after the check the manager gets one letter per cycle to hold 1-2-1s, adds a link to each summary, the person
  confirms the meeting; one reminder after 10 working days; HR sees who is late. New migration 0121.
- The 1-2-1 term is counted for each report; reports checked on a later day bring one more letter; HR sees whose step is
  next, and that nobody can hold the meeting when no manager is left.
- Two people from HR cannot overwrite each other's general description: the second one is told and keeps the typed text.
- Lists of peers that wait after the launch no longer end silently: a letter to whoever approves, a line in the
  administrators' letter, a list on «Моя команда», a warning at «Закрити цикл». New migration 0185.
- The launch page warns about reviewers added by hand (they cannot sign in and get no letters) and when nobody can check
  the report of HR. A report that was never opened is removed after its term, from the closing of the cycle. New migration
  0186.
- A record of another person at the address of somebody added by hand is listed as a mismatch, never joined.
- A form given out later has its own letter instead of a second «the survey has started», at most one a day per cycle.
- Nobody who has a manager approves an own list of peers, administrators included. Peers are proposed only where people
  choose them, and never from a test cycle for a real one. The 9-box names its own limits beside those of the reports.
- New per cycle, in «Блоки звіту»: ask the person to confirm reading the report, or not (default: ask).
- Reminders: a new cycle reminds in its middle, 3 days before the deadline, on the deadline day and on the next working day
  while it is still open; all of it can be changed in the draft. Cycles and drafts made before keep their schedule.
- A person gets at most one reminder letter a day over all cycles (held by the database); it lists the cycles. Whoever is
  told about a cycle for the first time today (their list of peers was approved after the launch, or they were added) gets
  no reminder of it on top.
- Surveys administrators get a short letter on the reminder days: a wide range, no names, no numbers. New migration 0140.
- The only colleague or only direct report asked about a person reads, before answering, that this group will not be in
  the report.
- The self review of a cycle launched from now on has no "cannot rate". New migration 0141.
- The final screen thanks the person and names who launched the cycle.
- An archived cycle can be deleted for good, by its typed name; its audit rows stay. New migration 0142.
- Employees page: location and length of service.
- New for HR: «Бібліотека рекомендацій», texts for low-scored competencies with the conditions they fit (score, role of
  the person, who scored low). HR approves each text; a changed text needs a new approval; nothing is deleted. 15 starter
  texts come as drafts. New migrations 0160 and 0161.
- New page for HR «Назви компетенцій» [Competency names]: which new name of a competency means an old one, so that two
  cycles can be compared after a rename. Links can follow each other, circles are refused, every change is audited and
  can be undone. It changes no score and no report. New migration 0170.
- New for managers: «Звіт команди» [Team report], from «Моя команда». The team score (from 3 people), a map of people and
  topics, and the comparison with the previous cycle over the same people and common competencies. The team is the one
  fixed at each launch; a report the manager cannot open is in no figure and is only named as not included
  (docs/anonymity.md). New migration 0175 (a read right).
- A report's comparison with the previous cycle, for cycles with the new scores: competencies renamed by HR are matched,
  the rest says «new» or «not rated», and a last row compares the total over the common competencies.
- Heat map: HR can switch the rows from departments to people and see the radar of a role (an own group, or people with
  or without direct reports; from 3 people). Executives keep departments only. In cycles launched from this version on the
  five colours are relative, about a fifth of the shown scores each, with a word; older cycles keep the fixed limits.
- Report blocks page: the topics of a draft can be renamed and regrouped there too (the same field as in the form).
- The log of openings has the team report, the people heat map and, as «comparison», the earlier reports behind a team
  comparison.
- **Changed:** peers are decided per person. At the launch the self, manager and direct-report forms go out; the peers of
  one person get theirs together, when their whole list is approved, at the launch or until the deadline after it. One undecided proposal holds
  the whole list of that person and nobody else. Why this links no answer to its author: docs/anonymity.md. Cycles
  already launched keep their behaviour. New migration 0150.
- The peers of a person's last finished cycle are proposed when they are added to a draft (without people who left, the manager and
  direct reports of today); the person confirms the list. A cycle copied with its peers brings proposals too, where people choose their own.
- Who put a list of peers together and who approved it is stored and shown. The limit of 6 peers is gone (a technical
  maximum of 50 stays).
- A cycle is not launched while somebody under review has no form at all.
- «Співробітники»: an admin can correct a manager and add a person by hand; both outlast the directory refresh, give no
  right to sign in and open no earlier report. An access state per person, and people who left keep a record. New migration 0151.
- **Changed (privacy):** no page or letter tells whether one person has answered, also not by comparing it before and after
  a list of one name is approved or a person is added. The progress page and the administrators' letter show one of two
  wide ranges, counted once a day from the forms given out at the launch; the count of people who have not started, the
  0% and 100% bands and the exact figures per person after the close are gone. The «too few answers» sentence no longer counts late people and
  re-issues and needs more short groups. A pulse wave shows no issued ballots until it is closed. The setup no longer says
  that an outside reviewer gave consent. «View as» (test and dev) shows no form as sent. All cycles, also running ones. New
  migration 0180. The full list is in docs/anonymity.md, «Who has answered».
- **Changed (privacy):** the employees page does not say who has signed in while a cycle runs, and never for people who were
  once asked to answer; the state «invited» is gone.
- **Fixed (privacy):** peers that an admin assigned are not proposed to the person in the next cycle, and leave a copied draft
  when the way of choosing changes. A manager or approver who did not know the proposed names sees them only after the person
  confirms the list. New migration 0181.
- A cycle remembers whether it was launched by the rules of this version, for the changes that follow; cycles launched
  earlier keep theirs. Nothing changes yet. New migration 0190.
- **Fixed (privacy):** a heat map row or cell with one or two people whose reports the reader cannot open is blank.
- Deleting a finished cycle: the audit rows that stay no longer name the people in their details.
- Participants step: a person who was removed is no longer offered again under «to be added».
- Opening results: cancelling a window whose opening has just finished says so.
- Progress page: an archived cycle is named as archived instead of linking to an empty results page.
- «Your report is available» is no longer lost when the cycle is archived before the mail goes out: it waits for the restore.
- Choosing colleagues: an admin who has a manager no longer sees an «approve» button on their own list, only «remove».
- **Changed for cycles launched from this version on:** the topic score and the total are weighted means of the groups
  (manager, peers, direct reports; the self review never counts), with two decimals, rounded half up at every step. Two
  managers are one group. A hidden group and a hidden question are in no score. Reports of earlier cycles keep their figures.
- New: weights (0-10) and the limits of the levels low / medium / high, one setting for the installation («Система»,
  administrators only), copied to a cycle at its launch. New migration 0130.
- New: levels as a word and a colour; the median of the department's totals beside the total (it replaces the team
  column in these cycles). The heat map uses topic scores there. Cycles of different formulas or weights are not compared.
  texts come as drafts. New migrations 0160 and 0161.
- New, in cycles where HR checks the reports: every topic with a shown score of 3.0 or lower gets a draft from the
  approved texts on HR's check page, or the mark "no matching text". HR edits, removes or writes texts before the mark
  "checked"; then the manager may change this one field until the report is opened to the person, and HR sees that and
  when. The report keeps its own encrypted copy. It replaces the built-in development tips in these cycles; earlier
  cycles keep them. A report with recommendations is marked on its own page. New migration 0165.
- **Changed:** archiving a cycle now also closes its reports to everybody (the reviewed person, managers, shared links,
  HR, executives, exports, the heat map and 9-box, the assistant) until the cycle is restored; before, it only left the
  administrators' list. Restoring gives everything back; nothing is deleted. The Archive button asks first. Cycles
  already in the archive are closed from this upgrade on. New migration 0109.
- The limit of 6 colleagues per person now holds when several people add at the same moment (enforced in the
  database). New migration 0110; 0150 replaces the six with the technical maximum above.
- While a cancellation is ordered and not yet carried out: no "the cycle is finished" mail (asked by hand or automatic),
  no change of who opens a report, and no next-step buttons on the progress and setup pages. New migration 0111.
- Progress page: HR without the admin right no longer gets the "open the results" button, which led to an empty page.
- Reporting a key leak asks for a tick first: one click no longer revokes all your keys.
- Docs: view-as (test and dev mode only) is named as the exception to "the admin scope opens no report" and to
  "view-as cannot write".
- Calibration: saving with nothing changed says so, before publication too.
- Opening results: «cancel the window» is gone once every holder has confirmed. It comes back when
  the opening reports a problem, the opening service is silent, or 5 minutes have passed since the last confirmation.
- Participants step: people chosen but not yet added stay chosen after changing a manager or removing somebody.
- Choosing colleagues: an admin can remove an approved colleague from their own list in a draft where admins or managers assign them.
- Progress page: the tile that counts people without a finished form is no longer called «not started».
- Participant support: the button hint no longer names a recovery file that does not exist.
- Progress page: the deadline date is the Kyiv date.
- Removing an outside reviewer's row from a draft withdraws the invitation and its unsent mail, with the usual audit line;
  drafts where the row was removed before the upgrade are put right by it. New migration 0112.
- Key holder page: the result line under the key file keeps its box and colour.
- Participants step: changing a manager works for addresses written with capital letters.
- Wording: the «window is open» message, and the number of people in a 9-box cell from 21 up.
- **Changed**, letters and participation of cycles launched from this version on (migrations 0203-0206): the share of
  sent forms is counted only halfway through the cycle, 3 days before the deadline and after the close, with one border of
  40%; at 40% or less every manager with people in the cycle gets the same short letter (setting of the draft, on by
  default). The 1-2-1 starts when the report is opened, only for a manager who receives it; HR sees whether there is a link
  and a confirmation, not the link. A new summary link is https (`SURVEYS_SUMMARY_LINK_HOSTS` may name the only allowed
  hosts). A named recipient who is not the manager is told that a report is available. The reminder after the deadline is
  sent only after an extension. After the close the HR list of the cycle may open «sent all forms / not all» by name.
- Letters «choose your colleagues» and «approve the list», also while the choice is open in a draft.

### Forms, lists, deadline, key holders (cycles launched from 0.1.20 on)

- All forms about a person go out together, when their list of colleagues is approved (step 1 switch, on by default).
  HR may approve a waiting list; nobody approves their own while they have a manager. An empty list can be approved.
- A role with no question switches that form type off instead of blocking the save. A direct report can be added by hand.
- A 360 cycle needs a deadline. Answers are refused after it; an administrator or HR may move it later for everybody.
  A sent form is not opened again; HR can give access again only for a form that has not arrived, before the deadline.
  A manager cannot decline the form about their report.
- `SURVEYS_SYSTEM_PEOPLE` (comma-separated addresses) keeps technical accounts off the key-holder list. New migrations
  0195-0199.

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
