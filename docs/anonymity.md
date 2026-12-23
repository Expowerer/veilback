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
| **Minimum group size** | Peers and direct reports are shown only in groups of at least 3. The threshold rises by one for each re-issued permission and for each reviewer added after launch. A hidden group shows no number. The heatmap and the 9-box apply the same floor of 3 to departments and cells. |
| **Fixed reviewer list** | From the launch on, the list is closed: nobody can approve, move or replace a reviewer, and the database refuses a new row too. One narrow door exists for an admin, until the deadline: a person who was not under review yet can be added with their whole set of reviewers in one step, and a person already under review can get one more reviewer, which raises the threshold of that group by one. So a group of the launch list that was to stay hidden cannot be opened later: it is shown only if the answers of the launch reviewers alone would have been enough. Outside reviewers cannot be added after launch. |
| **Locked settings** | Form, participants and visibility settings are locked at launch, and the database enforces it. Free text and outside AI are off by default and shown in the form when on. |
| **Published counts** | Issued permissions, received, rejected and destroyed answers are published on the trust page for every cycle, where the deployment has that page on. |

## Competency figures and the difference column

A competency row is the mean of the figures the same report already shows in its rows; hidden figures are not part of
it, so none can be worked back out of it. The difference column is the shown self score minus the shown average of the
others, and is blank when either is hidden or, in a competency or total row, when the two come from different
questions. Neither publishes anything new.

## Cycle CSV, summary and calibration hints

All three are built only from published figures and add none. The CSV of a whole cycle holds what HR sees report by
report, without comments. The summary on the heatmap screen is computed from the shown heatmap cells only, so it
has no company figure that hidden departments could be subtracted from. The calibration hints (HR only) average the
single-manager figures HR already sees in the calibration table; a single manager's score is not anonymous.

## Comparison with an earlier cycle

A report can show the average column next to that of the same person's previous published report, question by question
where the text is the same, and only where both show a figure. The earlier report is used only if the reader may open
it (their own, HR, or its approved manager), so it shows nothing new. A change between two cycles can still mean that
the group of people who answered changed, not only that their opinion did.
The CSV and the print view carry the comparison only if the earlier cycle also allows export. Showing it writes its
own line in the audit journal for the earlier report (kind "comparison").

## Team average in a report

A 360 report compares each published average with the average of the **other** people of the same department in the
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

## Warning about too few answers

While a 360 cycle is open, the progress page can tell HR one thing: «У деяких групах відповідей може бути недостатньо
для звіту» [In some groups there may not be enough answers for a report]. It names no group and no person and shows no
number. It is worked out once a day, after 09:00 Kyiv, by a scheduled job, never by opening a page. An anonymous group
is peers or direct reports: a manager and a second manager sign their scores, so theirs are not counted here (only a
cycle launched before this version can have two people under the plain manager role, and they count as a group). It needs 3 answers, plus one for each re-issued ballot, outside
reviewer and reviewer added after launch. The sentence appears when at least **two** groups are short. A cycle with fewer
than 5 groups that can reach their need gets no warning at all, only a sentence saying why. A form HR marked as done is
not counted as an answer. A group too small to ever reach 3 is left out: the warning is about answering, not about how
the cycle was set up.

Why two: with one short group as the trigger, no warning would say that everyone in every group of exactly three had
answered. Together with the progress ranges (0% / 1-49% / 50-99% / 100%, not started 0 / 1-4 / 5 or more), a missing
warning now says at most that all groups but one, not known which, have enough answers. At 100% the range itself already
says that everyone answered.

What it does not prevent:

- A single short group gives no warning.
- Someone who knows that one group is short (for example, they are in it and have not answered) reads a missing warning
  as «every other group has enough», which in a group of exactly three means all three answered. A person who arranges
  groups for this purpose, by setting up the cycle or adding people after launch, can do the same.
- A change from one day to the next says that some answers arrived in between, not whose.
- A re-issue counts only if it was carried out, so a warning that appears the next day can suggest that the form had been
  opened and not sent.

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
  cannot be turned into the other. In the overall average each manager answer counts once: two managers weigh more than
  one. Which managers open a report is fixed at launch and is never widened.
- One comment can identify its author by content, even after a rewrite (in test data also by style).
- Aggregates can reveal: if everyone in a group of three gave the same score, each of them is known to anyone
  who knows the group.
- After a re-issued permission one extra answer may be counted. "One person, one answer" cannot be proven,
  because nothing links a person to an answer.
- The server delivers the form's program, so an operator with full control of what is served could change it. The
  key check catches swapped keys, not a swapped form. The in-browser fingerprint button is not an independent check.
- Two key holders with database access could in theory collude before the data is destroyed.
- The coarse participation band moves at its edges: someone watching it can see when one more person changed it.
- The name an operator types when abandoning a real cycle is not verified.
- The last answers are written in a batch that may be smaller than 10. On a crash, answers waiting to be
  written are lost (counted in the published figures).
- Finished reports are encrypted in the database with a key kept outside it, so the database or a backup alone shows
  no report. The web server holds that key: whoever controls it can read every report, including the self review, a
  single manager's answers and the comments. See SECURITY.md, limitation 12.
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
outside AI paraphrase switch works only in test mode, or in dev mode with `SURVEYS_AI_PROVIDER` set. View-as exists only in test or dev mode. See
[test-mode.md](test-mode.md).

## A comment as written is never shown

For real data the report builder keeps a comment only when it came out of the AI rewrite. With the rewrite off, or
when a comment gets no rewrite, it is left out before the report is stored, and the raw answer is destroyed with
the others. When the AI service fails or the cost cap cannot cover the cycle, nothing is destroyed: the run rolls
back and can be repeated. Outside AI is refused for real cycles today, so a real cycle with free text or open questions does not
launch. Only test data can show a comment word for word.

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
