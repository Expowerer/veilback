# Trying the whole flow on test data

Two run modes are for trying things out ([operator-guide.md](operator-guide.md#run-modes)):

- **test**: a local demo with made-up people. There is no identity provider. It runs only on a database named
  `surveys_dev` with a localhost base URL.
- **dev**: real sign-in on the `surveys_dev` database. Every cycle is test data. Only people with a
  `surveys_*` grant may sign in.

Never put real answers into either mode.

## The test-cycle rule

| Mode | Which cycles are test cycles |
|---|---|
| test | name starts with `TEST` (e.g. `TEST spring 360`) |
| dev | every cycle |
| real | none |

In test and dev mode, launch, close, the unlock window, calibration, publication and the receipt check work only on
test cycles, and never on a cycle launched as real. Real mode goes by how a cycle was launched, not by its name: a
`TEST` name changes nothing there ([operator-guide.md](operator-guide.md#real-cycles)).

## Test sign-in (test mode)

1. Open `/app/login`. The page «Вхід» [Sign in] lists every person in the directory copy, with their roles
   as chips (HR, «Адмін циклів» [Cycle admin], «Керівництво» [Executives], «Тримач ключа» [Key holder],
   9-box).
2. Press a person to sign in as them. To switch, use «Акаунт» → «Вийти» [Sign out].
3. Every page carries the red banner «ТЕСТОВИЙ РЕЖИМ: реальні оцінювання не збираються. Усі дані вигадані.»
   [TEST MODE: no real reviews are collected. All data is made up.]

The directory and grants copies must already hold test people. The package has no seed script; your
deployment provides the test data. Test mode does not check the age of the copies.

## A full run

1. **Holders**: sign in as three people with the key-holder role (none of them an admin) and create and
   verify a key each ([key-holder-guide.md](key-holder-guide.md)). On dev, two are enough.
2. **Cycle**: sign in as an admin and create `TEST …`. Add questions, generate participants, choose
   settings, save ([admin-guide.md](admin-guide.md)).
3. **Launch**: pick the holders and launch. Launch makes four 2048-bit signing keys and can take a minute or
   more.
4. **Answer**: sign in as participants. In test and dev mode the form links carry the verification code, so
   nobody pastes it.
5. **Fake fill (only with `SURVEYS_TEST_FILL=1`; off by default)**: on «Прогрес» (dev mode), «Dev: заповнити
   тестовими відповідями» [Dev: fill with test answers] fills 30%, 70% or 100% of the open forms. It uses the real path: blind ballot, encrypted answer,
   relay, done flag. Scores are random, comments come from a short canned list. It runs in the background;
   reload the page. Each run is audited. A pulse wave with system-held keys has the same kind of button on its
   page (test and dev mode). Without the setting, or in any other mode, the buttons are not shown and their
   addresses answer 404.
6. **Close**: «Закрити цикл».
7. **Reshuffle and unlock**: the operator reshuffles, the admin opens the window, the operator starts the
   unlock worker, two holders confirm ([operator-guide.md](operator-guide.md#unlock-worker-and-reshuffle)).
8. **Results**: sign in as HR to calibrate and publish. Then sign in as the person, their manager and an
   executive to see what each one sees.
9. **Receipt**: as a participant, «Перевірити квитанцію моєї відповіді» on the home page, in the browser you
   answered from.

**Participant screens.** An admin sees what a person without any role sees at «Цикли» → «Екрани учасника»
[Participant screens]: home, my reviews, the form and the own report, in the real page templates with made-up
people and figures. Read-only; nothing about anyone is read. It works in every mode.

**View-as.** In test or dev mode, an operator can let named admins use «Переглянути як…» [View as] instead
of signing in as each person. It needs `SURVEYS_VIEW_AS_ADMINS` and `SURVEYS_ALLOW_IMPERSONATION=1`. The
viewer sees the app as that person, read-only. Start and stop are audited. To fill in and press as that person, use
[«Діяти як…»](#test-as-act-as-another-person).

## Test as… (act as another person)

«Діяти як…» lets one named admin walk a whole test cycle alone: they become another person for a while, fill in and send
that person's forms, choose peers, read a report, press the admin buttons. Unlike «Переглянути як…» it writes.

### Design

1. **Off unless asked for, never beside real data.** Its own setting (`SURVEYS_ACT_AS=1`), its own list of admins
   (`SURVEYS_ACT_AS_ADMINS`), only in test and dev mode. The database remembers for good that a cycle was once launched as
   real (`real_cycle_seen`, also after the cycle is deleted); with that mark the web app refuses to start with the setting
   and the database starts no acting and ends any that runs.
2. **The server holds the acting, the cookie only its number.** A row of `act_as_session` says who acts as whom and until
   when. Every request asks the database again: not stopped, not expired, the admin still holds `surveys_admin`, both
   people are still in the directory, no real cycle. The app also asks its own list. One admin has one acting at a time.
3. **The admin's session is set aside, not changed.** For one request the app sees a separate session of the acted person
   with its own CSRF token; afterwards the admin's own session is put back. So nothing of the acted person stays in it, and
   a page left open from before the start, before the stop or from another person cannot send anything.
4. **A closed list of actions.** Every state-changing address is named as allowed or refused; an address in neither list
   is refused (and a test fails). The database refuses again the tables of key holders, sign-in, rights, who sees the
   reports, the assistant and hand-sent mail.
5. **The journal names the admin.** Start, stop and every state-changing request give one line: the real admin and the acted
   person. A request line never says which address or form it was, and its time is cut to the hour. Business rows name the
   acted person as usual. An answer permit taken while acting marks the cycle for good.

### Switching it on

| Setting | Default | Effect |
|---|---|---|
| `SURVEYS_ACT_AS` | off | `1` lets the mode exist. In real mode the app refuses to start with it |
| `SURVEYS_ACT_AS_ADMINS` | empty | comma-separated addresses; each must also hold `surveys_admin`. Needs `SURVEYS_ACT_AS=1` |
| `SURVEYS_ACT_AS_SECONDS` | 7200 | how long one acting lasts, 60 to 28800 |

The admin opens «Акаунт» → «Діяти як…», finds a person and presses the button. A red bar on every page says who acts as
whom and has the button «Зупинити». When the time is over or the admin loses the right, the request that finds it out is not
carried out and the admin is back as themselves.

### What is not possible while acting

- anything of a key holder: the key pages, confirming a share, posting the cycle code. Opening a cycle whose keys the
  **system** holds is an admin step and works;
- changing rights or the directory: naming another manager for a report, correcting a manager, adding or removing a person;
- the step «Хто бачить звіти»: the list of HR, the recipients, the protected people (the database refuses it too);
- the assistant connections, the person's saved language, signing in, the pages of outside reviewers and inviting one;
- letters by hand: a reminder, the «cycle is closed» letter;
- **any letter that follows from a step taken while acting.** The database notes the step (migration 0218) and the sender
  queues none of its letters for that cycle from then on: after a launch the invitations, the letter to the approver of
  «Хто бачить звіти» and the ones about lists of colleagues; after a close the «closed» letter; after HR's check or an
  opening of reports the report and 1-2-1 letters; after a share the letter about it. What a request would queue itself
  (people added, a form issued again) is dropped. The daily run, which nobody started by acting, goes on as usual:
  the reminders before and after the deadline, the reminder to administrators, the low-participation letter and the
  late 1-2-1 reminder. To try a letter of a step, take that step signed in as yourself, in a cycle where it was not
  taken while acting;
- acting as a third person or «Переглянути як…» without stopping first.

The acted person is not marked as signed in.

### What stays

- A cycle with an answer sent while acting shows for good «У циклі є відповіді, внесені в режимі тестування», on the cycle
  page, the results, every report, its printed page and the CSV files.
- Drafts and copies of sent answers stay in the admin's browser under the name of the person they belong to, as when two
  people share one browser: acting as A, then B, then A again finds A's drafts, and B's or the admin's pages never show
  them. An unfinished pulse answer is the exception: opening a pulse form as somebody else in the same tab drops it.
- The view log of reports names the admin, not the acted person. Who may read a report is judged for the acted person:
  acting as somebody on the HR list or a recipient shows what they see, and a protected report stays closed to them.

## Test keys (launch and unlock without key holders)

**Warning:** a cycle run with test keys gives **no anonymity guarantee**. The server holds all three holder keys, so
it can open every answer. Use it only with made-up data.

With test keys the three "holders" are the system itself. Nobody needs a key file, and one admin can run the whole
cycle. All three must hold, and they are checked again at launch and at unlock:

1. the setting `SURVEYS_TEST_KEYS=1` (**off by default**);
2. test or dev run mode (a real-mode process refuses to start with the setting);
3. a TEST cycle (in test mode the name starts with `TEST`; on dev every cycle).

The server also needs `SURVEYS_MASTER_KEY`. The seat keys are derived from it and the cycle id and are never stored.

### A run

1. Create the cycle as usual. The setup page says that the next step offers test keys.
2. On the launch page use the card «Запуск із тестовими ключами» [Launch with test keys] and press «Запустити
   тестовий цикл із ключами системи». The choice of real holders is folded under «Запуск зі справжніми тримачами
   ключа (троє людей)» and still works; a cycle launched that way behaves as usual.
3. Answer, then close the cycle.
4. Reshuffle, open the unlock window and start the unlock worker as in [the full run](#a-full-run).
5. When the worker has published its key, the admin presses «Відкрити тестовими ключами» [Open with test keys] on
   «Відкриття результатів». No holder step follows. The worker builds the reports and destroys the raw answers.

A pulse wave has the same option: «Запустити хвилю з ключами системи» on the wave page, then the same unlock button.

### What you see on a flagged cycle

The "no anonymity" warning appears on the setup, launch and unlock pages, on the answer form, in the receipt check
and on the trust page. No holder names or fingerprints are shown, and no notification goes to a holder. The flag is
fixed once the cycle leaves draft, and the launch and unlock are recorded in the audit journal.

**Keep the setting and the master key until the results are open.** A flagged cycle has no human holders: with the
setting off the unlock button is gone, and with another master key the shares cannot be decrypted.

## Trial cycle on yourself

«Спробувати на собі» [Try it on yourself] in the list of cycles lets one cycle administrator go through a whole 360
cycle alone, on made-up data, on any installation, the real one included. It is not test mode and has nothing to do
with [test keys](#test-keys-launch-and-unlock-without-key-holders) as a setting.

### Switching it on

`SURVEYS_TRIAL=1` on the web app, **off by default**. It needs `SURVEYS_MASTER_KEY` (the process refuses to start
without it) and a running [unlock service](operator-guide.md#unlock-service). It does not depend on
`SURVEYS_TEST_KEYS`, `SURVEYS_TEST_FILL` or the run mode, and switches none of them on.

With the setting off:

- the list of cycles has no button;
- `/app/admin/trial` and everything under it answers 404;
- the database starts no trial (it takes a trial row only when the web app says so for that one transaction);
- an existing trial can still be removed: its owner finds the removal, and nothing else, at `/app/admin/trial`. It is
  also removed after 14 days. Its own form and report stay with its owner until then.

### What a trial is

- The administrator who starts it is the only person under review and the only real person in it. «Пробний керівник»
  [Trial manager] and «Пробна колега 1...5» are made up: addresses in the reserved domain `trial.invalid`, never in
  the directory, employees, groups, pickers, letters, summaries or statistics. The database refuses a made-up person
  in any other cycle and a second real person in a trial.
- The questions are the scored questions of a chosen draft, without comment boxes, or a short sample.
- Steps, all on one page: list of colleagues (three at least), launch, own form in the usual form page, the forms of
  the made-up people filled with random scores, closing, opening, check, publication, own report, acknowledgement and
  the 1-2-1 block of the report, where the meeting is confirmed as in a real cycle. Nobody is asked to hold it.
- The keys are the trial's own throw-away keys, derived from the master key and the cycle id, used for made-up
  answers only. **There is no anonymity**: the server can read everything, the administrator's own answers too, and
  the page says so. The check of the report, which in a real cycle another person of HR does, is one button here.
- Every page of it carries «Пробний цикл: решту ролей заповнює система».
- It is seen by its owner only: everybody else gets "not found", other administrators and HR too. No letter is queued
  for it. It never becomes a real cycle, does not count as a launched one, and is never "the last cycle" for
  proposals of peers or for a comparison.
- One per person at a time. «Видалити» [Remove] erases it with everything in it; after 14 days it is erased anyway.
  The audit entries of the trial go with it.
