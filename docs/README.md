# Veilback documentation

These guides describe the code on this branch. Each one is for one kind of user. UI labels are quoted as the
Ukrainian UI shows them, with an English gloss in brackets the first time a label appears.

| Guide | For |
|---|---|
| [roles.md](roles.md) | everyone: who can see and do what |
| [scopes-and-grants.md](scopes-and-grants.md) | admins and operators: the scope list, where grants come from, how they are synced |
| [admin-guide.md](admin-guide.md) | cycle administrators (`surveys_admin`) |
| [hr-guide.md](hr-guide.md) | HR (`surveys_hr`) and executives (`surveys_exec`) |
| [key-holder-guide.md](key-holder-guide.md) / [key-holder-guide.uk.md](key-holder-guide.uk.md) | key holders (`surveys_key_holder`) |
| [respondent-guide.md](respondent-guide.md) / [respondent-guide.uk.md](respondent-guide.uk.md) | every employee who answers |
| [operator-guide.md](operator-guide.md) | the person who installs and runs the service |
| [anonymity.md](anonymity.md) | anyone who asks "is this really anonymous?" |
| [pulse.md](pulse.md) | pulse / eNPS waves: rules, screens, limits |
| [assistant.md](assistant.md) | anyone who connects their own AI assistant, and operators |
| [test-mode.md](test-mode.md) | trying the whole flow on test data |

Security limits and how to report a vulnerability: [SECURITY.md](../SECURITY.md).

## Read this first: what this release can do

A **360 cycle** can run for real, from launch to published reports, when the process runs in **real** mode and the
operator has set `SURVEYS_REAL_CYCLES=1` (off by default). Its holders post a verification code for respondents.

**Test cycles** run without that setting:

- in **test** run mode: a cycle whose name starts with `TEST`;
- in **dev** run mode: every cycle (on dev all answers are test data).

In test and dev mode, [test keys](test-mode.md#test-keys-launch-and-unlock-without-key-holders) can replace the key
holders, with no anonymity. **Pulse** waves run only in test and dev mode.

The protocol has not had an independent security review ([SECURITY.md](../SECURITY.md), item 3). Read the limits
there before a real cycle. The run modes are described in [operator-guide.md](operator-guide.md#run-modes).

## The flow on one page

| # | Who | What | Screen | Cycle status after |
|---|---|---|---|---|
| 0 | operator | install, migrate, sync directory and grants, start web + relay | - | - |
| 1 | key holders | create and verify a key file once | «Ключ тримача» [Key holder key] | - |
| 2 | admin | create a cycle, add questions, participants and settings | «Цикли» [Cycles] | draft |
| 3 | employees, managers (or the admin) | pick peers; managers approve | «Обрати колег для оцінки» [Choose peers to review] | draft |
| 4 | admin | pick 3 key holders and launch | «Запуск: …» [Launch] | launched |
| 4a | the 3 holders (real cycle) | compare the cycle code, post one link for all staff, press «Код оголошено» [Code announced] | «Код циклу» [Cycle code] | launched |
| 5 | respondents | sign in, open each form, answer, send | «Мої оцінювання» [My reviews] | launched |
| 6 | admin / HR | watch progress, queue reminders, help with lost ballots | «Прогрес» [Progress], «Допомога учасникам» [Participant support] | launched |
| 7 | admin | close the cycle | «Закрити цикл» [Close cycle] | closed |
| 8 | operator | wait for the relay's close marker, then reshuffle the answers | command line | closed |
| 9 | admin | open a 48-hour unlock window | «Відкриття результатів» [Opening results] | closed |
| 10 | operator | start the unlock worker, pass its fingerprint to the holders | command line | closed |
| 11 | 2 of 3 key holders | confirm their key share in the browser | «Відкриття результатів» | closed |
| 12 | unlock worker | rebuild the key, build reports, destroy raw answers | - | closed (aggregated) |
| 13 | HR | read and check each report, then open the checked ones to the people | «Результати циклу» [Cycle results] | released (when every report is open) |
| 14 | employees, managers, HR, executives | read reports, heatmap, 9-box | «Мій звіт», «Моя команда», «Теплова карта й 9-box» | released |
| 15 | operator | retention purge, daily | command line | - |

## Cycle statuses

The cycle list shows these statuses: «Чернетка» (draft), «Триває збір» (launched), «Збір завершено» (closed),
«Звіти відкрито» (released), «Скасовано» (abandoned).

| From | To | What moves it | Who |
|---|---|---|---|
| (none) | draft | «Створити цикл» [Create cycle] | admin |
| draft | launched | «Запустити реальний цикл» [Launch real cycle] or «Запустити тестовий цикл» [Launch test cycle], with 3 holders (2 allowed on dev) | admin |
| launched | closed | «Закрити цикл»; the cycle's signing private keys are deleted in the same step | admin |
| closed | closed, aggregated | the unlock worker run: reports written, raw answers destroyed | 2 key holders + operator |
| closed | released | HR opens all reports; one that is not checked yet keeps the cycle `closed` (a cycle launched before 0.1.20: «Опублікувати весь цикл» [Publish the whole cycle]) | HR |
| closed | abandoned | automatic when the unlock worker starts and two holders reported a leak, or two holders have left a test cycle; on a real cycle with two holders gone, a command; no button exists | system, or the operator |

Notes:

- Nothing in a cycle's form or settings can change after launch. The database refuses it too.
- There is no way back from any status. A released report cannot be un-published.
- The deadline («Дедлайн») is only a hint shown to respondents. The cycle closes only when an admin closes it.
- An aggregated cycle stays `closed` until HR publishes the whole cycle.
