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

Launch, close, the unlock window, calibration, publication and the receipt check work only on test cycles.
A `TEST` name in real mode is not enough: real mode refuses them all.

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
3. **Launch**: pick the holders and launch. Launch makes four 2048-bit signing keys and takes about a minute
   or two.
4. **Answer**: sign in as participants. In test and dev mode the form links carry the verification code, so
   nobody pastes it.
5. **Fake fill (dev mode only)**: on «Прогрес», «Dev: заповнити тестовими відповідями» [Dev: fill with test
   answers] fills 30%, 70% or 100% of the open forms. It uses the real path: blind ballot, encrypted answer,
   relay, done flag. Scores are random, comments come from a short canned list. It runs in the background;
   reload the page. Each run is audited. In other modes the route does not exist.
6. **Close**: «Закрити цикл».
7. **Reshuffle and unlock**: the operator reshuffles, the admin opens the window, the operator starts the
   unlock worker, two holders confirm ([operator-guide.md](operator-guide.md#unlock-worker-and-reshuffle)).
8. **Results**: sign in as HR to calibrate and publish. Then sign in as the person, their manager and an
   executive to see what each one sees.
9. **Receipt**: as a participant, «Перевірити квитанцію моєї відповіді» on the home page, in the browser you
   answered from.

**View-as.** In test or dev mode, an operator can let named admins use «Переглянути як…» [View as] instead
of signing in as each person. It needs `SURVEYS_VIEW_AS_ADMINS` and `SURVEYS_ALLOW_IMPERSONATION=1`. The
viewer sees the app as that person, read-only. Start and stop are audited.

## Test keys (launch and unlock without key holders)

TODO(release 0.1.4): test keys

This option is being built on another branch and is not on this one. When it lands, an admin will be able to
launch and unlock a TEST cycle without key holders, and only when all three of these hold:

1. a deployment setting that is **off by default** is switched on;
2. the process runs in **test** run mode;
3. the cycle is a **TEST** cycle.

**Warning:** a cycle run with test keys gives **no anonymity guarantee**. The admin can open its answers
alone. Use it only with made-up data.
