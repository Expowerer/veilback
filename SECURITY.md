# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub: **Security → Report a vulnerability** on this
repository (a private security advisory). Do not open a public issue for a vulnerability.

Include what you found, how to reproduce it, and what an attacker gains. We aim to acknowledge a report
within 5 working days.

## Scope

In scope: the code in this repository (the `veilback` package: protocol core, migrations, jobs, web app,
vendored browser crypto bundle and its build manifest).

Out of scope: a particular deployment's infrastructure (reverse proxy, identity provider configuration,
database hosting, backups), and third-party dependencies (report those upstream).

## Added in v0.1.4

- **Real 360 cycles** (`SURVEYS_REAL_CYCLES=1`, off by default) and the verification code the key holders post.
  **Neither has had an independent review.**
- **Pulse / eNPS waves.** They reuse the 360 keys, relay, unlock and destruction path, with their own audience,
  issuance and result tables. **Pulse has had no independent review.** Real run mode refuses to launch a wave.
- **Test keys** (`SURVEYS_TEST_KEYS=1`, off by default; real mode refuses to start with it). The server derives all
  three holder keys from the master key, so it can open every answer of such a cycle. **A cycle run with test keys
  gives no anonymity.** Use made-up data only. **Test keys have had no independent review either.**
- Failed sign-ins are logged with a fixed reason class only.

## Added in v0.1.5

- **Questions by role, the manager and approver peer modes, the report export and pulse results by department.** None has
  had an independent review. Pulse by department is off by default and real run mode refuses it.

## Added after v0.1.15: opening real results without an operator

**Off by default. Not independently reviewed.** With `SURVEYS_UNLOCK_REAL=1` the unlock service serves real windows. It
signs every window key; a holder's browser checks the signature against the fingerprint that holder typed from a source
outside the application, and that the window is the open one the page shows, and sends nothing otherwise. While a service
key is registered there is no typed code. It takes the place of the operator who started a worker and
vouched for its key (rule U2). Two of three holders are still needed.

What it does not protect against:

- **Whoever changes the page script** the server sends (web process, host root, a proxy in front) can remove the checks.
  This is item 6 below, the same as for a hand-started worker.
- **Root on the service's host** can read the signing key file and the service's memory: sign its own window keys, or
  read the rebuilt cycle key during a run.
- **The database owner or a superuser** can fake a cycle's close, flush and reshuffle marks so that the service opens it
  early (two holders must still confirm), alter the stored answers, hide the alarms, or delete the registration of the
  service key so that the page asks for a typed code again (the holders then need a false code given to them outside the
  application). Removing only a signature gets nothing sent, and registering another service key does not work: the
  holders' saved fingerprints refuse it.
- **A holder who saves a fingerprint given by an attacker**, on a first or a new browser.
- **No person looks at a run any more.** With the manual worker an operator sees each run start.

**A stolen service signing key plus read and write access to the database** breaks this path: the thief plants their own
window key, signed, holders' browsers accept it, and two confirming holders give the thief enough to rebuild the cycle
key and read every answer of that cycle (the running service closes the window when it next looks, maybe too late).

Old answer rows: the service runs `VACUUM FULL` before it publishes a window key, and waits while an open transaction
keeps old row versions (it reads PostgreSQL's report, switched to English; a report it cannot read counts as unknown
and nothing is marked). The write-ahead log, replicas and backups are not touched.

## Added in v0.1.6

None of this has had an independent review.

- **Real and test cycles:** passing a published report to a named person (figures only, 90 days, audited).
- **Test and dev only, refused in real mode:** outside reviewers, the unlock service that opens results without an
  operator (real windows later got their own setting, see above), cancelling and deleting from the portal, the sample AI provider.
- **AI themes** are built from comments that are already paraphrased, never from the originals.
- **A comment as written is never put into a report of real data.** Without an AI rewrite the comment is left out,
  and a real cycle that would ask for comments does not launch. The launch rule is checked by the web app, the
  report rule by the aggregate job; no database constraint backs either.
- **`tools/verify_form.py`** lets anyone compare the form scripts a server sends with the published hash list. It covers
  the moment it was run. It is not an audit.

### Limits of the v0.1.6 additions

- **Outside reviewers never count toward the threshold of 3.** Each one raises the peer group's threshold by one (migration
  0080), so an admin who controls outside mailboxes cannot subtract their answers and be left with one colleague's.
  With the rule «small groups» on for a cycle the threshold holds comments only: scores of colleagues and direct reports
  are shown from one answer and can be guessed, everybody is told before answering (docs/anonymity.md). A group from
  which a form was cancelled after the launch keeps the ordinary threshold.
- **Guest sign-in is as strong as the guest's mailbox.** The link's token is in the URL fragment, which no server or proxy
  sees, and a code works only in the browser that asked for it. Whoever reads the mailbox, or the mail workflow live, can still open the link
  and ask for a code of their own. Do not keep saved executions of a mail workflow. In test and dev mode the inviting admin
  also gets a one-time link that needs no code.
- **Sharing starts with new cycles.** A report of a cycle launched before 0.1.6 cannot be passed on (migration 0079).
- **Two pulse breakdowns of the same people.** A wave does not launch while another wave with a different breakdown shares
  a person with it and is open or was launched in the last 30 days (migration 0081). Once a wave is aggregated its list
  of people is destroyed, so any wave with a different breakdown is then refused for the rest of the 30 days. Results
  published more than 30 days apart can still be compared by hand.
- **Two pulse waves of almost the same people.** When the audience of either was chosen, a wave does not launch if the two
  differ by 1 to 4 people on one side: subtracting the totals would give those people's answers. After the first wave is
  aggregated only its number of people is left, so then only the numbers are compared.
  **This rule has known gaps**, and they are one reason a pulse wave runs on test data only: (1) after aggregation, two waves
  of equal size that differ by one person are not caught; (2) waves are compared in pairs, so three or more overlapping waves
  can still be combined to single out a person; (3) the rule counts people asked, not answers, so a larger difference in
  which only one person answered is not caught. It can also refuse a harmless wave whose size is close to an earlier one.
- **Test answers can be told from real ones.** The buttons that fill in for others write fixed sentences. The pulse button works only on
  a wave with system-held keys, whose form says there is no anonymity. The 360 button exists in dev run mode only.

## Kept originals of a pilot comparison

With the rule «comparison with originals» on for a cycle, comments as written survive the count, sealed to the report
key, until the date the cycle named (docs/anonymity.md). The web process can open them; database backups hold them.

## Known limitations (v0.1.6)

These are known and tracked for a later release:

1. **Key-holder keys are bound to an e-mail address.** The integrity code on a holder's public key is an HMAC
   over the e-mail address, and leak records and the list of needed key files are matched by address. A key also
   records the person who registered it, so a new person at a reused address is not offered it (an address that was
   reused before migration 0063 is not detected, and the database's own launch check still compares by address). A
   person whose address changes must register a key again for new cycles. The seat in a launched cycle
   follows the person (unlock share, «Код циклу», the leaver check and warning, the admin-grant hold).
2. **Participant and report-access overrides are matched by e-mail.** Participant rows and per-report access
   overrides carry an address, not a person key. An address that is reused by another person can match rows
   that belong to the previous holder of that address until HR removes them. The named peer approver of a cycle is
   stored by address too.
3. **No independent cryptographic review.** The protocol (blind-signature ballots, HPKE answers, Shamir-split
   result key) and its implementations have not been reviewed by an independent cryptographer. Treat this
   release as unaudited.
4. **The web and worker processes hold the full cycle secret for a moment.** During launch the web process
   holds the whole result key before it is split and wrapped to the holders, and during aggregation the job
   holds the rebuilt key in memory. Whoever controls those processes at those moments can read answers; run
   them on a host with limited administrator access and no debugger or core-dump collection. Whoever runs the manual
   opening step can read all answers of that cycle in a normal opening, without anybody's collusion: the two holders
   hand their shares to a process that person controls.
5. **The participant's browser keeps local traces.** The receipt and its check data stay in the browser's local
   storage, and the browser's history and cache may show that the survey pages were opened. Anyone with access
   to that device or browser profile can see that this person took part (not what they answered, unless a draft or a
   copy of the answer is kept, items 14 and 18). Use a private window on a shared device, or clear the site data after the survey.
6. **The server serves the code that runs in the browser.** Whoever has full control of the server, or of what it
   serves, can change the form script. The verification code catches swapped keys, not a changed script. It also
   does not catch one key set, the same for everyone, whose secret was kept at launch (item 4).
7. **Two key holders together can open results.** With database access they can open a cycle's raw answers before
   they are destroyed.
8. **The range of sent forms can move once in a cycle.** It is counted once a day from the forms given out at the
   launch, so nothing an admin does to a running cycle moves it. The answer that moves it may be one person's; who reads it
   as that person's has to know where all the other forms stood. What was checked: docs/anonymity.md, «Who has answered».
9. **Backups** can hold raw answers after they are destroyed, until the backups expire.
10. **One holder alone can press «Код оголошено».** Nothing checks that the link was really posted. Respondents without
    the code cannot send an answer, so this delays a cycle; it does not reveal anything.
11. **The operator's name in an abandon is self-stated.** Whoever holds the job's database credential can type any
    work e-mail as `--operator`.

12. **Finished reports are encrypted in the database, but the web server can read them.** A report (with the calibrated
    score, its reason and the 9-box potential) is stored as AES-256-GCM ciphertext under a per-cycle key that is wrapped
    to a report key kept outside the database. Someone who has only the database, a dump or a backup reads no report.
    Whoever runs code in the web process, or is root on its host, has the key and the database login and reads every
    retained report. Still readable in the database: who was reviewed in which cycle, publication and acknowledgement
    times, the department, the version count, whether a score was calibrated, who set it and when, and the length of
    the ciphertext (a hint at how much comment text there is). A database writer could put an older ciphertext of the
    same person back. A lost key means every retained report is lost. Pulse results are not encrypted. This design
    has had no independent review.
13. **Reminders show who had not finished, to whoever reads the mail system.** They go only to people with an open
    form. The application shows no list and no count (no audit row for a reminder, and a mail that is no longer needed
    leaves no row), but the notifier, its relay and their logs see the recipients, and the database holds the queued
    rows until the cycle closes. With reminders in Teams on, the sending account's chats and read marks show the same.

14. **A kept copy of the answer.** So that a staff member can change a sent 360 answer, the browser keeps it, encrypted
    as in item 18, with what is needed to send a new version (that part, including the ballot's one-time private key, is
    not encrypted), until the deadline or «remove from this device». When the cycle stops
    being open for that person (closed early, cancelled), or its deadline moves, the copy is removed or updated at their
    next visit to a portal page in that browser, signed in as the same person. Signed out, or signed in as somebody else,
    only the deadline removes it, and a copy of a cycle without a deadline stays. The person can choose not to keep it.
    Whoever can use that browser profile can read and change the answer; someone with power over the person can ask to
    see it; and a changed page script served by the server (item 6) could read it later, not only while it is typed.
15. **Changing an answer.** (a) The database shows how many records of a batch were changes (more records than newly
    spent permits), not which records or whose. (b) Earlier versions stay, encrypted, until aggregation; two key holders
    who collude (item 7) could read them too. (c) A change waits in the relay's memory until the next batch, the close or
    a normal shutdown; a crash loses it and the earlier version counts. A closing batch can hold a single change. A batch
    right after a relay restart can hold a single answer too: repeats of already stored ballots count towards the batch
    size and write nothing. (d) A relay that silently drops a change cannot be detected, as for a first answer. An older
    version replayed by anyone does not win: the version number is inside the encryption. A browser whose profile was
    restored from an older copy is told "not confirmed" while the relay remembers the later version; after a relay
    restart it no longer does, so such a change can be reported as sent and not be stored. (e) A respondent can put up
    to 50 versions of their own answer into the database, one per batch; this cannot add to what is counted. Versions
    that cannot be read are counted once per permit at most, both for the stop on too many bad answers and in the
    published numbers, so one permit cannot stop a cycle. The same rule means that changes which all failed because of
    a faulty form script would not stop the cycle either: the earlier versions would count. A person with several forms
    can stop a cycle: three or more unreadable answers made with hand-made requests (more than 5% of the answers in a
    large cycle) stop it from being opened. Nothing is revealed or destroyed by this, and there is no way past the stop.
    (f) For a cancelled cycle nothing is read, and the published number of destroyed answers is at most one per spent
    permit.
    (g) Access logs, where a deployment keeps them, can show that a sent form was opened again and that a send followed.
    (h) **Not independently reviewed.**
16. **An address longer than work e-mails can change the stored length of an answer.** With 60 questions and a reviewee
    address of more than about 320 bytes, the ciphertext falls into a larger size class, which can hint at the role.
17. **A declined form is recorded until the cycle closes.** So that reminders stop and the form can be taken back, the
    database marks the row as declined. No page, export or audit row shows it to anybody but the reviewer, but whoever
    can read the database (or its backups), the web server's access log (the request paths) or the mail system (a
    person with nothing left to do gets no reminder) can notice it. Closing or cancelling the cycle erases the mark.
18. **A draft of an unsent answer is kept on the device.** The staff 360 form saves what is typed in the browser only:
    no request, nothing the server or HR could see. It is encrypted (AES-GCM, a new nonce each time) with a
    non-extractable WebCrypto key in IndexedDB; the person, cycle, role, reviewee and the form's questions are bound to
    it. It is deleted after a confirmed send, on decline, past the deadline, when the cycle stops being open, when the
    questions change, or with its button; apart from a send and the button, this happens at the next visit to a portal
    page in that browser (for the questions, to that form). Signed out or signed in as somebody else, only the deadline
    removes it. This protects against reading the stored text and a casual look. It does **not** protect against whoever
    uses the same browser profile, a copy of the whole profile (the key is kept in it), a malicious extension, or a
    changed page script served by the server (item 6). The names of the draft and of the kept copy are keyed
    hashes (HMAC with a second non-extractable key in IndexedDB): they show that entries exist and which belong to one
    cycle, not the cycle, role or reviewee. The same profile can still recompute them, the history of the browser shows
    the addresses of opened forms, and the code and receipt entries carry the cycle id. A browser without that key store
    keeps the plain name on an unfinished attempt. A browser that cannot do this keeps no draft and no copy, and the form says so.
19. **Two managers sign their scores; in cycles launched before 0.1.20 their weight is double.** Where a person has a second manager, both managers'
    answers and comments are shown separately and by name to those who open the report, so neither is anonymous, and each
    counts once in the overall average (in later cycles both are one group with one weight). Which managers open the report is fixed at launch for people of cycles launched
    from this version on; a reviewed person may still show the scores without comments to another person where sharing is
    enabled (see the access level), which includes a manager who was not chosen. Cycles launched earlier keep the old
    rule (the directory manager at publication, or the one HR names).

Fixed and no longer limitations: the sign-in `state` is bound to the browser that started it (a pre-auth nonce
cookie checked in constant time), the launch-time check that a key holder is not an administrator of the same
cycle, and the exclusion of the ballot re-issue table from the emergency/backup path.

The anonymity model itself (blind-signature ballots, browser-side HPKE encryption, split result keys,
reporting thresholds) is not affected by these items.
