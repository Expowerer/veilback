# Admin guide: running a 360 cycle

For people with the `surveys_admin` scope. Every step below requires that scope unless a step says otherwise.

> In this release, launch, close and the unlock window work only for test cycles: names starting with `TEST`
> in test mode, every cycle in dev mode. In real mode they refuse with «Лише для тестових циклів у POC» [Test
> cycles only in the POC]. See [README.md](README.md#read-this-first-what-this-release-can-do).

Before you start, check «Система» [System] (see [operator-guide.md](operator-guide.md#the-system-screen)). If
the directory or grants copy is stale, every admin action is refused until the operator's sync job runs.

## 1. Create a cycle

Screen: «Цикли» [Cycles], `/app/admin/cycles`.

1. In the «Новий цикл» [New cycle] card, type a «Назва циклу» [Cycle name], up to 200 characters.
   For a test cycle in test mode the name must start with `TEST`.
2. Press «Створити цикл» [Create cycle]. The cycle opens in the four-step builder with status «Чернетка»
   [Draft].

The builder steps are «1 · Тип» [Type], «2 · Форми» [Forms], «3 · Учасники» [Participants] and
«4 · Налаштування» [Settings]. Changes in steps 1, 2 and 4 are kept only when you press «Зберегти» [Save] in
step 4. Step 3 saves each action at once.

## 2. Questions (step 2, «Форми»)

1. Press «Шкала» [Scale] to add a question. Every question uses the same 1-5 scale for all roles.
2. Type the text (up to 500 characters). Use ↑ ↓ to reorder and «Видалити» [Delete] to remove.
3. Tick «+ відкрите питання» [+ open question] to give the question a comment box. The box appears only if
   free text is on (step 4).
4. Up to 60 questions. Empty rows are dropped on save.

A cycle with no question cannot be launched.

## 3. Participants (step 3, «Учасники»)

1. Press «Згенерувати з довідника» [Generate from the directory]. **Everyone in the directory copy** becomes a
   participant. For each person the builder creates:
   - a self review;
   - a review by their directory manager;
   - the mirrored review of the manager by the person.

   Pressing the button again («Додати відсутніх із довідника» [Add those missing from the directory]) adds
   new people and keeps every manager you changed. There is no button to remove one person from the cycle.
2. To change one person's manager for this cycle only, pick a name in the row and press «Змінити» [Change].
   «— без керівника —» [no manager] removes the manager review. The directory itself is not changed. A
   changed row shows «змінено для цього циклу» [changed for this cycle].

   This is refused (message «Частину пар не додано…») when the new manager is already an approved peer of
   that person, or the other way round. One person may not sit in two groups of the same report.

### Adding a directory reviewer

Use this to add a reviewer who is in the directory but not in the generated set.

1. Under the participant count, pick the person being reviewed («Кого оцінюватимуть») and the extra reviewer.
2. Press «Додати рецензента» [Add reviewer]. The extra reviewer becomes an approved peer of that person.

It is refused («Не додано: …») when:

- the reviewer is already a participant;
- the person already has 6 peers;
- the pair is a duplicate;
- the reviewer is that person's manager or direct report in this cycle.

There are no outside addresses.

## 4. Settings (step 4, «Налаштування»)

| Setting | Values | Default | Notes |
|---|---|---|---|
| «Дедлайн (за Києвом, необовʼязково)» [Deadline, Kyiv time, optional] | date and time | empty | must be in the future; respondents see it; it does **not** close the cycle |
| «Що менеджер бачить у звіті підлеглого» [What the manager sees in a report's report] | «Стислий звіт» [Summary] / «Повний звіт» [Full] | Summary | on this branch the summary is the figures without comments |
| «Як обираються колеги для оцінки» [How peers are chosen] | employee proposes, manager approves / «Колег призначає адміністратор» [The admin assigns peers] | employee proposes | see below |
| «Рівень доступу до звіту» [Report access level] | view / share / full | share | only narrows; see [roles.md](roles.md#report-access-levels) |
| «HR бачить коментарі» [HR sees comments] | on / off | off | |
| «Вільний текст (коментарі)» [Free text] | on / off | off | off: no comment fields, and an answer that carries comment text is rejected at aggregation |
| «Зовнішній ШІ для перефразування коментарів» [Outside AI to paraphrase comments] | on / off | off | needs free text; the switch works only in test mode, elsewhere it is disabled with «Недоступно, поки не підтверджено умови обробки даних» [Unavailable until the data processing terms are confirmed] |

All settings, questions and participants are locked at launch, and the database enforces the lock. The form
shows respondents what the manager and HR will see.

### Reviewer selection mode

- **Employee proposes, manager approves** (default): each participant proposes 3 to 6 peers on «Обрати колег
  для оцінки». Their directory manager approves, removes or adds peers. The admin sees every list and can do
  the same for anyone.
- **Admin assigns** («Колег призначає адміністратор»): only an admin adds peers, on the same screen, under
  «Усі списки циклу» [All lists of the cycle]. The rows are approved at once. Employees and managers see
  «У цьому циклі колег для оцінки призначає адміністратор…» and cannot propose or approve.

  Limits in this mode:
  - at most 6 peers per person (enforced);
  - fewer than 3 only shows a «менше 3 колег» [fewer than 3 peers] warning;
  - a peer group below the anonymity threshold of 3 is hidden in the report;
  - a peer may not be that person's manager or direct report in the cycle.

In both modes, peers can be added while the cycle is a draft or launched. After launch an approved peer
cannot be removed; only a pending proposal can.

## 5. Key holders and launch

Screen: «Запустити цикл» [Launch cycle] in step 4, or `/app/admin/cycles/<id>/launch`.

Before launch, each future holder registers a key on «Ключ тримача» ([key-holder-guide.md](key-holder-guide.md)).
Only people with an active, verified key who are not `surveys_admin` appear in the pickers. A candidate who
is no longer in the directory is marked «⚠ немає в довіднику» [not in the directory]. Do not pick them.

1. Pick three different people for «Частина ключа 1/2/3» [Key part 1/2/3]. In dev mode the third may stay
   empty: then both holders are needed to open results (2 of 2).
2. Press «Запустити тестовий цикл» [Launch test cycle]. Launch generates four signing keys and can take
   1-2 minutes at the default key size. Do not press it twice; a second press only leads to the progress page.
3. The page then shows «Цикл запущено» [Cycle launched] and each holder's fingerprint. Holders compare it with
   their own key page.

Launch refuses, with nothing written, when:

| Reason | Message |
|---|---|
| not a test cycle in test or dev mode (always in real mode) | «Лише для тестових циклів у POC» |
| the cycle is not a draft | «Цикл уже не чернетка.» |
| not 3 different holders (2 or 3 on dev) | «Потрібно три різні тримачі ключа.» / «Потрібно два різні тримачі ключа.» |
| a holder is a cycle admin | «Адміністратор опитувань не може бути тримачем ключа: …» (checked by the app and by a database trigger) |
| a holder has no active key | «Немає активного ключа в: …» |
| the server has no master key | «Запуск не налаштовано (немає майстер-ключа).» |
| the cycle has no question | «У циклі немає жодного питання…» |
| a stored holder key fails its integrity check | «Ключі тримачів не пройшли перевірку цілісності. Запуск скасовано.» (names no holder) |
| directory or grants copy is stale | «Дані прав доступу застаріли…» |

Launch does not check that participants exist. Generate them first.

### Telling respondents the verification code

On a real deployment each respondent is asked once per cycle to paste a verification code «з листа або
повідомлення про запуск» [from the launch e-mail or message]. It proves the server did not swap the cycle's
keys for that person. This branch has no screen that shows that code to the admin, and the launch e-mail
does not contain it. In test and dev mode the form links carry the code, so respondents never paste it.

## 6. During the cycle: progress, reminders, support

«Прогрес» [Progress], `/app/admin/progress` (admin and HR).

- While the cycle runs, the page shows only the overall band («0%», «1-49%», «50-99%», «100%»), the number
  of participants and a coarse "not started" count («0», «1-4», «5+»). It shows no per-person status.
- «Нагадати» [Remind] queues **one** reminder to **all** participants of the cycle, for 10:00 Kyiv time on
  the next workday. Only one can be queued per cycle per day. A second press says «Нагадування на сьогодні
  вже в черзі…». The page never tells you how many people will get it or who has answered.
- What a reminder does today: it creates a queued request. Mail goes out only if the operator runs the
  notification sender with a mode other than `off` and a configured notifier. With the default `off`,
  nothing is sent. The sender also mails all participants at launch, and two days and one day before the
  deadline if one is set (a date that falls on a weekend moves back to Friday).
- Lost ballot or "I answered but it says not done": HR uses «Допомога учасникам» (see
  [hr-guide.md](hr-guide.md#participant-support)).

## 7. Close the cycle

1. Open the cycle in «Цикли». When it is «Активний», a «Закрити цикл» [Close cycle] card appears below the
   builder.
2. Press it. The cycle becomes «Завершено» and its signing private keys are deleted. No new ballot can be
   issued. A form that is still open shows «Цикл закрито» [Cycle closed].
3. Optional: «Надіслати повідомлення про завершення» [Send the completion notice] queues one "cycle
   completed" mail to all participants, once per cycle. A second press says it is already queued or sent.

Close refuses in real mode and for a cycle that is not launched.

## 8. Open the unlock window

Screen: «Відкриття результатів» [Opening results], `/app/unlock`.

A closed cycle appears here once the relay has written its close marker (within about 15 seconds after close,
while the relay runs).

1. If the card says «Очікує службового кроку перед відкриттям результатів» [Waiting for a service step], ask
   the operator to reshuffle the cycle's answers
   ([operator-guide.md](operator-guide.md#unlock-worker-and-reshuffle)).
2. Press «Відкрити вікно доступу до результатів» [Open the access window]. The window lasts 48 hours.
3. Ask the operator to start the unlock worker for the window id. The worker prints a short window
   fingerprint to the operator, who passes it to the holders outside the app.
4. The card shows each holder as «очікує» [waiting] or «✓ ключ перевірено» [key checked], and the worker
   version the holders should compare.
5. «Скасувати вікно» [Cancel window] deletes every share sent so far. You can open a new window later.

The window cannot be opened when the cycle is not closed, the relay has not flushed it, it is not
reshuffled, or it is already aggregated. Only one window can be open at a time.

## 9. Aggregation and destruction

When two holders have confirmed (the worker waits 30 seconds for a third), the worker does all of this in one
transaction:

1. Rebuilds the cycle key in memory.
2. Decrypts every answer and builds one report per person.
3. Writes the reports.
4. Records the receipt list.
5. Deletes every raw answer, spent ballot token, signing key and wrapped key share.
6. Publishes the counts (issued, received, rejected, destroyed) on the trust page.

If anything fails, nothing changes, the shares are deleted, and the window shows a fixed result message.

Report rules:

- a peer or direct-report group with fewer than 3 answers is hidden;
- the threshold rises by one for each ballot HR re-issued for that group;
- the self review and a single assigned manager are shown on their own.

After this the card shows «результати відкрито» [results opened] and HR can calibrate and publish
([hr-guide.md](hr-guide.md)).

## 10. Abandoning a cycle

There is no abandon button on this branch. A closed, not yet aggregated cycle is abandoned automatically
when the unlock worker starts and finds either of these:

- two of its holders reported a key leak;
- two of its holders are no longer in the directory.

The answers are destroyed unread. The counts are published with the reason, and the trust page shows
«Цикл залишено: …» [Cycle abandoned]. A cycle that is still launched cannot be abandoned, and nothing can be
undone.
