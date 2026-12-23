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
viewer sees the app as that person, read-only. Start and stop are audited.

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
