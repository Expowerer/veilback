# Anonymity in plain words

The binding text is [SECURITY.md](../SECURITY.md); where the wording here differs, it wins. Inside the app the page
«Як захищена анонімність» [How anonymity is protected] (`/app/trust`) explains the same to respondents. A deployment
can switch that page off; then the app shows neither it nor what it would publish (counts, script hashes, retention).

## What the design protects, and how

| Protection | How it works |
|---|---|
| **Blind-signed ballot** | Before answering, the browser asks for a one-time permission. The server signs it "blind": it sees only a disguised version, so it cannot link the permission to the person who asked. The permission works once, for one person, role and cycle. The scheme is partially blind RSA with public cycle data, after the draft `draft-irtf-cfrg-partially-blind-rsa-02` (not yet an RFC). |
| **Encryption in the browser** | The answer is encrypted (HPKE) before it leaves the browser and is sent to a separate relay without the session cookie. The relay checks the permission and stores the ciphertext. It never logs a request or an address. |
| **Key check** | The form checks the cycle's keys against a code. In a real cycle the key holders compute it in their own browsers and post one link for all staff; the app and its mail do not give it. So swapping one person's keys, to recognise their answer, makes their form refuse to send. It does not protect against a changed form script. |
| **Draft on the device** | A half-filled staff 360 form is saved only in the browser, encrypted, and deleted after sending. The names of the draft and of the kept copy are keyed hashes: they name no cycle, role or rated person. Nothing about it goes to the server, so neither the server nor HR learns that a draft exists. It does not protect against whoever uses the same browser profile: see SECURITY.md, limitation 18. |
| **Changing an answer** | Until the deadline the browser that sent an answer can send a later version. No new permit: the ballot carries a one-time key made in the browser, hidden inside the blind signature, and each version is signed with it. A version is stored as one more encrypted record, nothing is overwritten, and aggregation counts only the last one. So nothing shows which earlier record was replaced. |
| **Split key, 2 of 3** | The key that opens answers is split into three parts at launch (Shamir), each encrypted to one key holder. Any two open the results. Holders are never cycle administrators. The launch page warns, without refusing, when a holder is rated in the cycle: two holders together can technically open all answers, also about themselves. |
| **Role-split database** | The web role knows who got a permission but cannot read answers. The relay role can add answers but cannot read who is who. Only the aggregation role reads answers. See [operator-guide.md](operator-guide.md#database-roles-and-why-they-are-split). |
| **Aggregation, then destruction** | When two holders confirm, one transaction builds the reports, then deletes every raw answer, spent permission, signing key and key share. |
| **Minimum group size** | Peers and direct reports are shown only in groups of at least 3. The threshold rises by one for each re-issued permission and for each reviewer added after launch. A hidden group shows no number. The heatmap and the 9-box apply the same floor of 3 to departments and cells; in a cycle started with the current rules it is 4, a figure is also hidden when it holds one to three people whose report the reader cannot open, and the 9-box has no tab while nobody can set potential. |
| **Fixed reviewer list** | A list of reviewers is closed when its forms go out: nobody can approve, move or replace a reviewer then, and the database refuses a new row too. For the self, manager and direct-report forms that is the launch. The list of a person's peers may wait past the launch until it is approved; it then goes out whole, once (see «Peers approved after the launch»). One narrow door exists for an admin, until the deadline: a person who was not under review yet can be added with their whole set of reviewers in one step, and a person already under review can get one more reviewer, which raises the threshold of that group by one. So a group that was to stay hidden cannot be opened later: it is shown only if the answers of the reviewers of the closed list alone would have been enough. Outside reviewers cannot be added after launch. |
| **Locked settings** | Form, participants and visibility settings are locked at launch, and the database enforces it. Free text and outside AI are off by default and shown in the form when on. |
| **Published counts** | Issued permissions, received, rejected and destroyed answers are published on the trust page for every cycle, where the deployment has that page on. |

## Peers approved after the launch

The question: if peer forms go out person by person after the launch, can the time or the batch of issue, a letter, a
counter or a database row link an answer to its author? The reviewers who must not be told apart are the peers of **one**
person. The answer is no, on one condition, which the database holds: **the peers of one person get their forms together
or not at all**. A list with one undecided name sends nobody, also not the peers approved before.

| Trace | What it shows | Why it does not name an author |
|---|---|---|
| The ballot | cycle, reviewed person, role | No date, batch or list number is in it. The signing key belongs to the cycle and the role and is made at the launch, so a late list has no key of its own. |
| Database rows of who may answer | when a ballot was taken (`issued_at`, as for every form), when a list was approved | The approval time is one value for the whole group. When each peer opens the form is up to them, as for a list of the launch. |
| Stored answers | order of writing, in batches of at least 10 ballots of the cycle (the last one may be smaller) | An answer about a person whose list came late can only be in a late batch. That is true for all of the group alike, and the answers do not say whom they are about until the results are opened. |
| Letters | who was invited and when | The invitation goes to the whole group in one pass and names nobody. It shows who was **asked**; whoever chose and approved the list knows that already. A peer who already had a letter about this cycle that day gets this one the next day; whether anybody answered plays no part. |
| The range on the progress page | nothing | It is made only from the forms given out at the launch: a late list never moves it (see «Who has answered»). |
| Report | the group's average from 3 answers | The threshold of a list sent late is the same 3: nobody of the group could answer before, so no earlier smaller group exists to compare with. |

What would link, and is refused: sending the approved half of a list first (the first answer would be the first peer's);
adding one peer to a list that still waits; opening an approved list again. The last way in, one more reviewer after the
list is closed, keeps its price of one answer more.

What stays true as for every list: whoever approves a list knows who is on it; a group of three where all three gave
the same score reveals it; a person with access to the database and two key holders' shares together is outside this
protection. Late lists leave their peers fewer days, so more of these groups may stay hidden; the page says so.

## Competency figures and the difference column

In cycles launched before 0.1.20 (for later ones see the next section) a competency row is the mean of the figures the same report already shows in its rows; hidden figures are not part of
it, so none can be worked back out of it. The difference column is the shown self score minus the shown average of the
others, and is blank when either is hidden or, in a competency or total row, when the two come from different
questions. Neither publishes anything new.

## Topic scores, totals and two decimals

Cycles launched from 0.1.20 on (older ones keep their figures and formula) have weighted scores with two decimals; the
formula is in [hr-guide.md](hr-guide.md#scores). It was checked for what a reader could work back out of it:

| Question | Result |
|---|---|
| Would a hidden group that still counts show? (the total uses everybody, the table hides the group) | **Yes, always.** Manager 4, colleagues 3.67 shown, direct reports 1 and 2 hidden: a score of 3.06 gives 3 × 3.06 − 4 − 3.67 = 1.51, so their mean is 1.5. So a hidden group is in no score, at any number of decimals. |
| Would a hidden question inside a shown topic? (3 colleagues answered one question, 2 of them the other) | **Yes, always.** 5, 4, 4 is shown as 4.33; the mean of all five answers would be 3.20, and 5 × 3.20 − 13 = 3 = the two hidden answers. With one hidden answer it would be that very answer. So a topic is made only from the question figures the report shows. |
| Would the exact mean of all shown answers of a topic? | **A little.** It depends on how many people answered each question, which the report does not say. A reader who is also one of the group could then sometimes know that everybody else gave the same score. So a group's topic figure is the mean of its shown question figures; when nobody skipped a question this is the same number, up to the rounding. |
| Do two decimals say more than one? | Not to a reader outside the group: up to 10 answers, the sum was already known from one decimal when everybody answered. See the limit below. |

What follows: every topic score, total and level is made from figures shown in the same table and from nothing else, so
it can be checked by hand and adds nothing. Whatever the answers of a hidden group are, the stored report is the same to
the byte (`tests/test_surveys_scoring.py`). Two managers are one group in the score; both are signed anyway. A group that
drops out of a topic or of the total is marked hidden or not asked in its own column, as before. The heat map and the
summary keep one decimal: two would say more about a single person of a small department.

**Exact to the end** (formula 3: cycles launched after the upgrade of 0.1.20 that brought the new rules). The same
steps are made on exact fractions from the answers and only the shown figure is rounded, half up, two decimals. What
goes in is unchanged: only the groups the report shows, question by question, so a hidden group or a single answer is
still in no score. A score is then no longer always what a hand calculation from the rounded table gives (it can differ
by one hundredth), and with more than 10 answers to a question it could, in rare cases, say a little about how many
answered. The report keeps the total and the topic scores also as fractions, encrypted like the rest, for team figures;
no page, file or log shows them. A cycle that only the self review is left of says «not enough data»: no zero, no level.

**Median of the department.** In these cycles a report has no team column; next to the total stands the median of the
totals of the other people of the department. The person the report is about
does not get it: not on their own report, in print or in a file. It needs at least 4 others in these cycles (3 in older ones), and, as in
«Team average in a report», never one or two of them unknown to the reader.

What it does not prevent:

- A reader who is also one of the anonymous group (HR who answered as a colleague) can see from two decimals how many
  people answered a question, if somebody skipped it, and so sometimes knows that all the others gave the same score. With
  one decimal this was possible too, in fewer cases.
- With an odd number of others (5 and more) the median is the exact total of one of them. It never says whose, but somebody who knows
  the order of the team may guess. A reader of several reports of one department may learn the totals of the unknown people
  (three or more) as a list, without names.

## Heat map

A row needs at least 3 people, and a cell 3 figures. For a reader who can open some of the reports (their own, those of
their direct reports, a shared one) there is one more rule, the one of «Team average in a report»: a row or a cell with
one or two people unknown to that reader is blank, since the rest could be subtracted. The summary is made from the same
cells. HR can open every report, so for HR nothing is blank because of it.

## Cycles launched with the new rules: no lists by score, HR staff in no summary

In these cycles the reports about people of HR (the protected people of the cycle) enter no department map, summary,
9-box, median, team figure or file; the pages say so without a number. There is no list of people ordered or placed by
score: the heat map has no rows of people, the radar of a role and the calibration table are closed, the 9-box has
counts and no names, and the potential of a person is not set there (setting it moves a count, which would tell the
result band of that person). The department map needs 4 people in a department. The HR right alone opens no report, so
the map treats HR as any reader who knows only their own and received reports. Analytics appear when every report of
the cycle is open; until then the page says how many reports are not.

HR on the cycle's list never sees scores of a report about a person who holds the HR right today. Participation by name
is for that list only, after the answers are destroyed.

The file of such a cycle is an anonymous summary: the department map as the screen shows it, with no names, no number of
reports per department and no figure of one person. An assistant answers only about the person's own report.

## A report the person opens themself

In cycles launched from 0.1.20 on the person a report is about may open it, for a limited time (90 days at most), to one HR
person of the cycle's HR list or to their direct manager, and take it back at any time. Nobody else can do this for them, and
the reader cannot pass it on or take a file. The reader sees this report only: no comments as written, no team average, no
earlier cycle; an HR person also sees the summaries of comments when the cycle shows those to HR. The report of an HR person
or of a protected person can go to the direct manager only. Every opening is logged and shown to the person. Figures made of
several reports count whoever was ever given one of them this way.

## Cycle CSV, summary and calibration hints

All three are built only from published figures and add none. The CSV of a whole cycle holds what HR sees report by
report, without comments. The summary on the heatmap screen is computed from the shown heatmap cells only, so it
has no company figure that hidden departments could be subtracted from. The calibration hints (HR only) average the
single-manager figures HR already sees in the calibration table; a single manager's score is not anonymous.

## Comparison with an earlier cycle

A report can show the average column next to that of the same person's previous published report, question by question
where the text is the same, and only where both show a figure. The earlier report is used only if the reader may open
it (their own, HR, or its approved manager; in cycles launched from 0.1.20 on their own or a chosen recipient, not by
the HR right), so it shows nothing new. Two cycles whose scores
were made by different formulas or weights are not compared: the block says so and has no figure. A change between two cycles can still mean that
the group of people who answered changed, not only that their opinion did.
The CSV and the print view carry the comparison only if the earlier cycle also allows export. Showing it writes its
own line in the audit journal for the earlier report (kind "comparison").

## Team average in a report

In cycles launched before 0.1.20 a 360 report compares each published average with the average of the **other** people of the same department in the
same cycle. The department is the one frozen at release. People who left later stay in, so the figure never changes
between two views. There is no figure when fewer than 3 others have a published score, or when the reader can open some
of those reports and fewer than 3 of the averaged people are left unknown to them. A shared report has no such column.

What it does not prevent:

- People of one team who pool their own scores and team figures can work out a colleague's score.
- A share that has expired or been withdrawn is not counted as something the reader knows.
- A share given after the figure was seen is not foreseen: a reader who saw the team figure and is later given
  access to some of the averaged reports then knows more of them than the rule assumed, and may work out another.
- An executive who also reads the heatmap (which leaves out people who had left by publication, but keeps those who
  leave later) can compare the two when somebody had left by publication.

## Team score and comparison of two cycles

The team report is offered for cycles created from migration 0315 on (`SURVEYS_TEAM_REPORTS=1`: every cycle; `0`: off).
Its table by type of review takes each cell from the total row of the person's own report: a hidden group is an empty
cell, is in no total and in no average, so nothing on the page changes with what is hidden. Participation counts are not
shown: beside the counts of the shown groups they would give the number of answers of a hidden group by subtraction. The team score is the mean of
the totals of a manager's direct reports, from 3 people up; in cycles launched with the new rules from 4 published
reports, with their median, made of the exact totals, and the comparison needs 4 people who are in both cycles. The comparison with the
earlier cycle uses only people who are in the team in both cycles, and only competencies both reports have.

Three people in a mean do not protect anybody here, because the same page shows several means:

- **Somebody leaves or joins.** Totals 3.12, 3.55, 4.08 and 2.27: the earlier team score is 3.26, the comparison over
  the three who stayed says 3.58. 4 × 3.26 − 3 × 3.58 = 2.30, so the leaver's 2.27 is known to within 0.04.
- **A known total.** Team score 3.58 of three people, one's own total 3.12 and one more known, 3.55: the third is
  3 × 3.58 − 3.12 − 3.55 = 4.07 (really 4.08). With only the own total known, the sum of the other two is known.
- **A missing competency.** If one person was not rated in one competency, the team total and the competency rows of
  the same page together give that person's total.

So there is one rule on the team report page, and it is stronger than a minimum: **a report the reader cannot open never enters a team figure
that reader sees.** What the figures are made of is then open to the reader anyway, and nothing hidden can be computed,
whoever joins, leaves or was left out. The functions (`core/cycle_compare.py`) enforce it themselves: a report that is
not marked as open to the reader is treated exactly like no report, and a test changes hidden reports at random and
checks that no figure moves. They also show no difference between cycles counted by different rules (formula, weights).

"Open" is decided for each cycle on its own, by the right to open that report now: checked by HR or published, the reader
is a manager fixed at that launch, not left, not archived, not the reader's own. A manager who got the team this year does
not see last year's figures, and last year's manager does not see this year's. People without such a report are named as
«not included»; the page never says why. Anybody else gets the answer of a cycle that does not exist.

The heat map with people as rows and the radar of a role are for HR only, who may open every report of a published cycle.
Executives get neither: figures of a role next to those of the departments could be subtracted from each other. A
relative colour is worked out from the figures the same map shows, so it adds nothing to them.

What it does not prevent:

- A manager who tells the team its score: in a team of three, each member then knows the sum of the other two; told
  the comparison as well, they can work out the total of the one who left.
- A figure for somebody who cannot open the reports (a whole department, for example) must not be made with these
  functions, and 3 people are not enough for it either: any two such figures of one cycle would have to differ by no
  person or by at least 3 people whose reports that reader cannot open.

## Warning about too few answers

While a 360 cycle is open, the progress page can tell HR one thing: «У деяких групах відповідей може бути недостатньо
для звіту» [In some groups there may not be enough answers for a report]. It names no group and no person and shows no
number. It is worked out once a day, after 09:00 Kyiv, by a scheduled job, never by opening a page. An anonymous group
is peers or direct reports: a manager and a second manager sign their scores, so theirs are not counted here (only a
cycle launched before this version can have two people under the plain manager role, and they count as a group). It is short when fewer than 3 answers have arrived from it; unlike in
the report, a re-issued ballot, an outside reviewer or a reviewer added after launch raises no number here. The sentence appears when at least **two** groups are short. A cycle with fewer
than 5 groups that can reach their need gets no warning at all, only a sentence saying why. A form HR marked as done is
not counted as an answer. A group too small to ever reach 3 is left out: the warning is about answering, not about how
the cycle was set up.

Only the forms given out at the launch count, to people of the company who can sign in: a person added later, a list
approved later and an outside reviewer change nothing. A re-issue is not counted either, since it is carried out only for
a form that was not sent.

How many short groups it takes: two more than one person can keep short alone, that is the largest number of groups in
which one person answers, plus two. With fewer, no warning would tell somebody who has not answered yet themselves that
everybody in every other group of exactly three has. A cycle with too few groups for that rule gets no warning at all.

What it does not prevent:

- Fewer short groups than that give no warning, so a missing warning does not mean that every group has enough.
- Two or more people who tell each other that they have not answered know more short groups than the rule allows for.
- A change from one day to the next says that some answers arrived in between, not whose.

## Who has answered

The promise: while answers are collected nobody, HR and administrators included, learns whether a chosen person has
answered, not by putting pages together and not by comparing two looks before and after something they do themselves.
Everything that depends on it, and why it is safe:

| Place | What it depends on | Why it does not tell |
|---|---|---|
| Progress page | one of two ranges, «less than half» / «about half or more» of the forms | Counted once a day, never when the page is opened; only the forms given out at the launch to people of the company who can sign in; a form HR marked as done is not counted as sent. No word for «nobody» or «everybody», no number of people who have not started, no state of a person. No range at all with fewer than 10 people or when one person holds more than a quarter of the forms. |
| Letter to administrators on reminder days | the same stored range | It goes out whether or not anybody is reminded, and says no more than the page. |
| «Too few answers» sentence | answers per group | See the section above. |
| «Нагадати» [Remind] | who still has a form | The page says only that the reminder is queued. No count on the page, in the audit journal or in the job's output. |
| Support page (mark as done, give access again) | whether the form was sent or begun | One fixed text for every outcome, and neither action moves the range or the sentence. The search shows who was asked, not who answered. |
| Employees page | whether the person has ever signed in | Not said for anybody while any cycle or pulse wave is running, and never again for a person who was once asked to answer. |
| Outside reviewers in the setup | the consent, which is given when they first come | Not shown; the list says «invited» or «withdrawn». |
| «Система» [System], mail queue | mails waiting | Reminders, mails about a form opened again and sign-in codes of outside reviewers are left out. |
| A form its reviewer declined | the reviewer's mark | Shown to nobody else; the refusals of other pages do not change with it. |
| Adding people, lists of peers, removing a peer, moving the deadline, closing | nothing | None of their checks or messages reads an answer or a permission. Removing an approved peer is refused with one text. |
| Pulse wave page | permissions taken | Nothing until the wave is closed. |
| Trust page | counts of a cycle | Only of a cycle that is over; totals. |
| Audit journal | the request to give access again | In a cycle started with the current rules every request leaves the same line, carried out or not; an older cycle has a line only when it was carried out. No page shows these lines. |
| Giving access again | whether the form has arrived | A form that arrived is never opened again, and after the deadline nothing is. The person gets the usual notice only when something was issued. The group then needs one answer more. |
| «Переглянути як» [View as], test and dev only | the pages of another person | Every form is shown as not sent, also when it was. |
| The fill-in buttons, dev only | who has not answered themselves | They tell how many forms they filled. They do not exist outside dev run mode. |

`tests/test_surveys_no_live_participation.py` plays the attack: HR approves a list of one name, or adds one person, at a
moment of their choice, and opens every page before and after, for every number of other answers. The pages are the same
whether that person has answered or not.

**Cycles launched from 0.1.20 on.** The range is counted only twice during collection (halfway, 3 days before the
deadline) over a base fixed at the first count, with one border of 40%. That count also fixes both days and whether
there are too few people for any word; a later extension adds no count, and a form HR marked as done leaves the base; the letter to managers about few forms is judged at
the same two moments for each manager's own direct reports, over the forms given to them to fill in. It reads only whether
a form was sent, which nothing links to an answer; only the list of managers to write to is stored, with no figure. A team
with fewer than five people who have a form gets no letter, nor does one where a person holds more than 40% of the forms:
there the letter itself would say who has not sent. Somebody who gets another letter of the daily run that day finds it inside that one. A form given out after the first count moves nothing. A form given out before it counts like any other:
whoever chose to give it out could not look at a range before and after. After the close, and only once the answers are
destroyed, the HR list of the cycle may read by name whether a person sent all their forms (never how many, about whom or
when; not for a person who was given one or two forms about other people, not under 10 people; logged). Who is left out
is decided by the forms given out, and a declined form counts as not sent, so the list never tells that somebody declined. That tells that such a person is
inside the «n» of the reports they were asked about; this was chosen knowingly. In such cycles the two paragraphs below
about the exact figure hold, the list by name aside.

**After the close** it stays so: the progress page keeps the range (counted once more, after the end) and no exact figure
per person. A report says how many people of a group answered; a list of who sent what would say who they are. Nobody
needs the exact figure to finish a cycle. (Until 0.1.19 the page showed finished and assigned forms per person after
the close.)

**A person nobody answered about** has no report. That says that neither they nor any of their reviewers sent a form. In
cycles launched from 0.1.20 on only the HR list of the cycle reads it («Звіту немає» [No report] on «Звіти» [Reports]),
once the results are open. Every other reader, administrators and HR outside the list included, gets one text about
every reviewed person on «Звіти», no list of names on «Результати циклу» [Cycle results], and a refusal for any step with
one report by name; the pages are the same whether somebody has a report or not. In older cycles HR sees it and an
administrator does not see the name.

What remains, and why it is accepted:

- The answer of a person who was there at the launch can be the one that moves the range, which happens at most once in a
  cycle and is seen the next morning. To read it as that person's, one would have to know that every other form stood
  exactly at the border: several people would have to tell. A reader who knows only their own form cannot
  (the same test checks every case).
- Whoever sets up a cycle and knows from elsewhere who will not answer (somebody on long leave) has a smaller group to
  guess in. The rules about 10 people and a quarter of the forms limit this, they do not remove it.
- A person who never signed in, and whose participation records are already purged, is again shown as such: the old
  reports, if they are kept longer, then have one candidate less for their «n».
- The logs of the mail system show who was reminded (see «Honest limits», 6).

## Names of an earlier cycle's peers

A list proposed from the last cycle names the anonymous group of a report that was already read. So:

- peers assigned by an admin are never proposed: the person was never shown them. A copy of such a cycle keeps them for
  the admin; when the mode of the copy is changed to one where the person sees the list, they are removed;
- until the person confirms the proposal, or somebody who knew it changes it, its names are shown only to whoever had them in
  hand then (the person, who entered and who approved the list) and to admins. A new manager or approver reads that
  there is a list. If they add a name, the old list goes, and a guessed name gets the same refusal as a wrong one.

## Honest limits

From [SECURITY.md](../SECURITY.md) (known limitations):

1. Key-holder keys are bound to an e-mail address; a changed address means re-registering.
2. Participant rows and report-access overrides are matched by e-mail; a reused address can match the
   previous holder's rows until HR removes them.
3. **No independent cryptographic review.** Treat the release as unaudited.
4. The web process holds the whole result key for a moment during launch, and the aggregation job during
   aggregation. Whoever controls those processes then can read answers.
5. The browser keeps local traces (receipt, stored attempt, history, cache) that show a person took part. A draft of
   an unsent form is kept there, and, if the person keeps a copy so as to change the answer (the default for staff, can
   be unticked or removed), the sent answer until the deadline. Both are encrypted, but the key is in the same browser
   profile: whoever uses that profile can read them (SECURITY.md, limitation 18). After an early close it is removed only when the same person next
   opens a portal page in that browser: see SECURITY.md, limitation 14.
6. Reminders go only to people with an open form. The application shows nobody who or how many that is, but
   whoever can read the logs of the mail system can see who was reminded, so who had not finished. If reminders also
   go to Teams, the same is true of the sending account's chats and read marks.
7. A form opened again by HR is announced to its owner alone (home page, one mail). The same mail-system logs show
   who got that mail, so whose form was opened again. The database keeps the mail request only until it is sent, and
   never after the cycle stops running.

From the trust page:

- The self review and the answer of a single assigned manager are shown on their own, with the comment if
  the report has it.
- **Two managers.** A person may have a second manager. Each of the two is a labelled single answer: not anonymous, never
  hidden by the group threshold, never mixed with anyone. The report names which of them is which, so both sign their
  scores, and the form says so before they answer. A ballot still carries no name or address, only the role
  (`manager` or `manager2`); the second manager's ballot is signed with the manager key under its own metadata, so one
  cannot be turned into the other. In the overall average of a cycle launched before 0.1.20 each manager
  answer counts once, so two managers weigh more than one; in later cycles both are one group. Which managers open a report is fixed at launch and is never widened.
- One comment can identify its author by content, even after a rewrite (in test data also by style).
- Aggregates can reveal: if everyone in a group of three gave the same score, each of them is known to anyone
  who knows the group.
- After a re-issued permission one extra answer may be counted. "One person, one answer" cannot be proven,
  because nothing links a person to an answer.
- The server delivers the form's program, so an operator with full control of what is served could change it. The
  key check catches swapped keys, not a swapped form. The in-browser fingerprint button is not an independent check.
- Two key holders with database access could in theory collude before the data is destroyed.
- The range of sent forms can move once in a cycle; see «Who has answered» for what that may tell.
- The name an operator types when abandoning a real cycle is not verified.
- The last answers are written in a batch that may be smaller than 10. On a crash, answers waiting to be
  written are lost (counted in the published figures).
- Finished reports are encrypted in the database with a key kept outside it, so the database or a backup alone shows
  no report. The web server holds that key: whoever controls it can read every report, including the self review, a
  single manager's answers and the comments. See SECURITY.md, limitation 12.
- The address of a report has a random key instead of a person, another one in every cycle (from 0.1.21 on), so a browser's
  history or a proxy's log names nobody. The key opens nothing by itself and is not the reference in the journal. An older
  address, which had the e-mail, leads on only for somebody who may open that report.
- Every opening of someone else's report (manager, HR, a shared link, and the lists that show several people's scores)
  is written to the audit journal: who, when, and the report's random reference, never a name. A repeat within 10
  minutes counts once.
- Database backups can hold raw answers until they expire, for as long as the deployment keeps backups.
- A reviewer can decline one form (not the self review), until the deadline and only before a permission to answer it
  was issued. No reason is asked and no page shows it to anyone else; for progress, counts and thresholds it is a form
  nobody answered. The database does hold the mark until the cycle closes (see SECURITY.md). Taking the form back is
  possible while the cycle runs, also after the deadline.

Pulse results by department (off by default, test and dev only; [pulse.md](pulse.md#results-by-department)):

- The department travels inside the encrypted answer and is what the browser says; a false one that stays within the
  department's headcount cannot be detected.
- The label is self-declared: a few colluding people who send a department's label with known scores can work out the
  one other answer in it.
- One extra label in a fully answered department hides the whole breakdown.
- A member of a group of 5 learns the average of the other 4.
- Comparing two waves by hand can show the answer of a person who moved between departments.
- Until aggregation the web role can see who took a ballot in a department, not what they answered.

## Where the run modes differ

In real mode a 360 cycle can be launched only if the operator has set `SURVEYS_REAL_CYCLES=1`, and later steps work
only on cycles launched that way. In test and dev mode those steps run only on test cycles (names starting with
`TEST` in test mode, every cycle in dev mode) and never on a real one. Pulse runs only in test and dev mode. The
outside AI paraphrase switch works only in test mode, or in dev mode with `SURVEYS_AI_PROVIDER` set. View-as exists only in test or dev mode. It is
the one exception to the report access rules: an allowlisted admin sees the reports the viewed person may open (the
view log names the admin). «Діяти як…» [Act as], also only there and never on a database that saw a real cycle, lets
a listed admin fill in and send forms as another person: whoever does it knows those answers. Such a cycle carries a
permanent mark. The journal names the admin and the acted person, never the form. The rules of who sees a report hold for
the acted person; no report or HR score of a real cycle can be reached this way. See [test-mode.md](test-mode.md).

## A comment as written is never shown

For real data the report builder keeps a comment only when it came out of the AI rewrite. With the rewrite off, or
when a comment gets no rewrite, it is left out before the report is stored, and the raw answer is destroyed with
the others. When the AI service fails or the cost cap cannot cover the cycle, nothing is destroyed: the run rolls
back and can be repeated. Outside AI is refused for real cycles today, so a real cycle with free text or open questions does not
launch. Only test data can show a comment word for word.

## Anonymity rules that can be switched on

Some rules can be changed by a switch: «Система» → «Правила анонімності» [System, Anonymity rules]. Every switch is off
by default, and the rest of this page describes the product with all of them off.

| Switch | What it changes for people |
|---|---|
| «Малі групи» [Small groups] | the report shows scores of groups with 1–2 answers; everyone who answers is warned |
| «Зміни після запуску» [Changes after launch] | a person can be removed from a cycle and a wrong form cancelled; an answer already sent stays counted |
| «Файли» [Files] | everyone can save as CSV or print what they see on the screen |
| «Повний звіт для HR» [Full report for HR] | if a person opened their report to HR, HR sees all of it, with comments; authors know this in advance |
| «Коментарі підсумком» [Comments as a summary] | a real cycle's report shows an overall summary of the comments |
| «Коментарі як написано» [Comments as written] | a real cycle's report shows comments in the words they were written; the author may be recognised |

A switch whose feature is not built yet shows «Ще не готово» [Not ready yet] and cannot be turned on.
This is so for «Коментарі як написано» only.

With «Файли» on, in a cycle at the level that allows export, a reader may save as CSV or print what their page shows: one
report, or several reports of one cycle once all of them are open (never for a reader of one report). HR on the list gets
the total and the competency scores only. A file says who made it and when, is logged, and the person sees it on their
report. A saved file stays with its owner after any access ends, and several files can be set side by side. No file is
made while viewing or acting as somebody else.

With «Повний звіт для HR» on, the HR person a person opened their report to also reads the summaries of the comments,
while the access lasts, and with «Файли» on may save or print that page. The people who write comments are told so
before they answer. The direct manager a report is opened to gets neither comments nor a file.

### Small groups

With «Малі групи» on, the rest of this page changes for that cycle as follows.

- The score of a group of colleagues or direct reports is shown and counts in the topic score and the total from one
  answer. One single colleague has their own line, never merged with the manager's.
- Comments do not change: a summary still needs three authors, and a comment is never shown from a smaller group.
- Everybody is told before the first question and in the invitation: the only person in a role that their rating will be
  visible, a group of two that it can be guessed, a larger group that scores are shown also when one or two answer.
- The number of answers is not kept in the report.
- There is no list by name of who sent all forms: next to a shown score it would say who is behind it.
- An earlier cycle under the other rule is not compared: the page says the scores were counted differently.
- With «Зміни після запуску» also on, a group from which a form was cancelled or a colleague removed gets the ordinary
  rule again (three answers or more, plus the usual additions), whether that form had been sent or not. Who is left to
  answer was chosen after the launch: a group cut down to one person would otherwise appear only if that person
  answered. Such a group, with fewer answers, is neither shown nor counted, and reads «hidden», never «no answer». A
  person who answered is told so before answering, on the form.

What can still be learned. The reader of a report who knows who was asked learns the answer of a single colleague, and,
from two answers, the other one if one of the two tells theirs; question averages ending only in ,00 or ,50 suggest
that two people answered. «No answer» in a group says nobody of it answered. A person invited as an outside reviewer,
or somebody who says they did not answer, narrows the rest down further.

The lock:

- The system administrator turns a switch on or off.
- A test cycle uses a switch that is on. A real cycle also needs the confirmation of the security owner (the right
  `surveys_security`), who is never the person that turned it on and holds neither `surveys_admin` nor `surveys_hr`.
  Without it the launch is refused, by the web application and by the database.
- A confirmation is for one version of the rule's text and one turning on. A changed text, or turning the switch off and
  on again, asks for a new one.
- The launch writes the state of all switches into the cycle. Nothing done on the page later changes a launched cycle.
- Every action is logged with who and when; the log can only be added to.

A limit: the database functions take the name of the person from the web application, as all functions here do. Whoever
controls the web server could forge a confirmation; the log and the security owner's own record make that visible, not
impossible.

One rule has no switch: a real cycle is not launched with more than one key holder from HR.

### Changes after launch

With this switch a colleague or a direct report can be taken off a launched list, or a wrong form cancelled, until the
deadline. One person asks and gives a reason (the reviewee's manager, HR, or the person who approves that list), another
one confirms (the reviewee's manager or HR). The reviewed person does neither, and an administrator of the cycle has no
right as such. A confirmed removal can be taken back until the deadline, again by two people: the form then works as
before, its owner gets one letter that it is open again, the same whether they had answered, and the group keeps the
ordinary threshold. Nothing in this step reads whether the form was sent, begun or declined:

- The person who cancels, the journal and the list show the same for every form. No letter goes to the form's owner;
  those who can confirm get one letter that a request waits.
- An answer already sent stays counted. A form not yet sent gets no new permit, no second access and no reminder; its
  owner reads one sentence. A form already open in a browser with its permit can still be sent, and is counted.
- The counts do not move: the cancelled form stays in the base of the participation range, of the warning about too few
  answers, of the letter about few forms and of the group threshold. In the list by name after the close it is left out.
- The report of a group that lost a form keeps no number of answers and no agreement band: forms given out, minus the
  cancelled one, set beside the number would say whether that person answered. A person with a cancelled form gets a
  report even when nobody answered, so that the report's existence says nothing. For a summary of the comments the
  cancelled forms do not count as given out.

What can still be learned: a group keeps the number of answers it needs, so after a cancellation it may stay out of the
report; who sees that it is in the report learns that enough of the others answered, as without a cancellation. If HR had
given a second access, the person took the new permit and did not send, and the form was then cancelled, the group may
stay hidden where it would be shown had the first answer been there.

## One summary of the comments per competency

A cycle launched with free text shows no single comment to anybody: not rewritten ones, and not the signed comments of
managers. (Cycles launched before this rule keep the two sections around this one.) At the opening, for one person and
one competency, the job counts the different authors among peers and direct reports together who left a text; several
texts of one author count once, the self review and the managers are not counted and not read. An author counts, and is
read, only with at least one text of five words or more on that competency. Below three authors there
is no summary for anybody, HR included. At least four peer and direct report forms together must also have been given
out about the person (always one more than the authors needed): with three forms a summary would say that all three
wrote. The number needed is higher when a ballot was issued again or one person was asked
both as a peer and as a direct report, and follows a higher threshold of the cycle.

From that number on, the outside AI writes one text for the competency. The application refuses it when it repeats a
sentence or four words in a row of a comment, carries a name from the directory or any capitalised word inside a
sentence, digits, Latin words, quotation marks, first person, words that say who wrote or how many, or tells something as
the view of one person. A refused or unusable answer for one text leaves no summary; the page then shows
the same neutral line as for fewer than three authors or forms, so the line says nothing about the number. Without an AI key the reports are not opened and
nothing is destroyed, whether anybody wrote or not. The originals are
destroyed with the answers in the same transaction and are never a fallback. The text is stored encrypted inside the
report, is made once and cannot be edited through the portal. The call and token limits are compared, before the first
request, with every person and competency of the cycle, whoever wrote; the refusal carries no number, and the job gives
its progress signal by the clock, not once per summary. The person and the recipients of the report read it; HR
on the list of the cycle only if that was chosen before the launch, and never for a protected report. It is not in any file or in the answers to a person's assistant. The check is
mechanical: it misses a paraphrase that keeps an author recognisable, an inflected or translated quotation, and a name
that is neither in the directory nor capitalised. Three authors is a small number: a reader who wrote one of the texts,
or learns what two authors wrote, can tell which part of the summary comes from the third. The name check is broad on
purpose: an ordinary word that begins like a first name of the directory also hides a summary.

When the outside service refuses one text or answers it with nothing, only that summary is hidden. When the service fails
(no answer after the repeats, an error, or not one request of the run answered) or a call or token limit is used
up, the opening does not happen: everything is rolled back, in a real and in a test cycle, and the opening page says that
it may be repeated. Until the repeat the cycle stays closed and the encrypted answers, the wrapped key shares and the
spent permits stay as they were; the key shares confirmed in that window are deleted, so two holders confirm again in a
new window. A service that stays down keeps the encrypted answers for as long; the operator can switch the service off, and
the opening then goes on without summaries.

## Comments in a real cycle, and the pilot comparison

Both are anonymity rules (above), off until switched on and, for a real cycle, confirmed by the security owner.

**Comments as a summary.** A real cycle may then collect comments. They go to the outside AI service only to make one
summary per competency (the rules of the section above), through OpenRouter with zero data retention; without that the
reports do not open and nothing is destroyed. The comment of a manager is shown as written, signed.

**Comparison with originals.** A pilot: the cycle names a deletion date (within a year) in its draft. After the count,
the original comments of colleagues and direct reports behind each stored summary, and the summaries, are kept in a
store of their own until that date. Each text is sealed to the report key, has a random identifier and nothing else: no
author, person, group, question, score, time or order, and nothing that pairs an original with its summary. Nothing is
kept unless at least 3 people of the cycle got a summary. Only people named by the security owner for that cycle read
it (never anybody with the administrator or the HR right, and nobody who in that cycle answered, was reviewed or
was a manager); every opening is recorded; which text is the
original shows after the reader marks it. The retention job deletes the texts after the date, the security owner earlier
by hand; the totals of the marks and the record of openings stay.

What can still be learned: a comment can be recognised by its content and style, above all by a reader who wrote one of
them; a reader who also sees a report can match its summary and guess whom the originals on that subject are about; the
two kinds are usually told apart by how they read. Whoever runs the server, with the report key and the database, reads
the texts. Database backups and not-yet-vacuumed pages hold them after deletion, until the backups expire; after a
restore, a deletion made by hand has to be repeated (the retention job repeats the dated one).

## What the AI rewrite does

The rewrite takes two steps for each comment. First the model lists, as data, the words that could point to the author
or to the matter (names, companies, projects, tools, the subject of the work, dates, the author's own circumstances),
the durations and amounts that must stay, and the tone. Then it rewrites the comment with that list: the same problem
or praise, the same scale and force, nothing added. The application then checks the rewritten text itself: no listed
word (compared by a crude stem), no first person, no "author" or "feedback", no number or Latin word that is not in the
list of durations and amounts, at most 300 characters. A text that fails is asked for once more, with the reason; after
that the comment is hidden. The check is mechanical: it misses synonyms, hints and some inflected forms, and the list
itself comes from a model. A rewrite can still identify its author, and durations are kept on purpose. Check the model
with [ai-rewrite-check.md](ai-rewrite-check.md). The AI is used for comment texts and their themes only: it never
computes or changes a score.

Every comment is sent, the self review and a single assigned manager's comment included, in one random order over
the whole cycle. A comment the model says cannot be made safe, or whose rewrite fails the check twice, or for which
the model does not return a usable list, is not shown at all, not even as a quote in a test cycle. In a cycle with at
least 5 reports in which this happened, the comments section of every report says that some comments of the cycle
were hidden: no number, and nothing about which report, question or group. In a smaller cycle there is no such line.
Whether the model hides the right comments is its judgment, not a guarantee.
