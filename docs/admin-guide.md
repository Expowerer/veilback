# Admin guide: running a 360 cycle

For people with the `surveys_admin` scope. Every step below requires that scope unless a step says otherwise.

> Which cycles you can launch and act on depends on the run mode. In test and dev mode: test cycles (names starting
> with `TEST` in test mode, every cycle in dev mode). In real mode: real 360 cycles, if the operator has turned
> them on (`SURVEYS_REAL_CYCLES=1`). See [README.md](README.md#read-this-first-what-this-release-can-do).

Before you start, check «Система» [System] (see [operator-guide.md](operator-guide.md#the-system-screen)). If
the directory or grants copy is stale, every admin action is refused until the operator's sync job runs.

## 1. Create a cycle

Screen: «Цикли» [Cycles], `/app/admin/cycles`.

1. In the «Новий цикл» [New cycle] card, type a «Назва циклу» [Cycle name], up to 200 characters.
   For a test cycle in test mode the name must start with `TEST`.
2. Press «Створити цикл» [Create cycle]. The cycle opens in the four-step builder with status «Чернетка»
   [Draft].

The builder steps are «1 · Тип» [Type], «2 · Форми» [Forms], «3 · Учасники» [Participants] and
«4 · Налаштування» [Settings]. Changes in steps 1, 2 and 4 are kept when you press «Далі» [Next] or «Зберегти» [Save]. Step 3 saves each action at once, but only when nothing is waiting to be saved:
otherwise the page asks you to press «Зберегти» first.

Intro text (optional, up to 4000 characters): the purpose of the survey, instructions and how the feedback will be
used. A reviewer sees it above the first question, with the paragraphs as typed. It is copied with the cycle and
cannot be changed after launch.

## 2. Questions (step 2, «Форми»)

1. Press «+ Додати питання» [Add a question] and pick a type: «Оцінка 1–5» [Score 1-5], «Оцінка 1–5 з коментарем» [Score
   with a comment] or «Відкрите питання» [Open question, no score]. The type can be changed later in the row.
2. Type the text (up to 500 characters) and tick who answers it («Хто відповідає»); every role needs at least one
   question. Under «Інші формулювання для ролей» [Other wordings for roles] a question can have its own text for the self
   review, the manager and direct reports. It stays one question in the report.
   A row can also name a **competency** («Компетенція»): questions with the same name stand together in the form and the
   report, the rest follow under «Інші питання» [Other questions]. **Required** («Обовʼязкове»): a reviewer cannot send
   without a score or «Не можу оцінити» [cannot rate], or, for an open question, without text. A comment box beside a
   score stays optional. Only the reviewer's browser checks this: the server cannot read an answer.
3. Comments and open questions need free text (step 4). If it is off, the page offers to switch it on with one press.
4. «Додати з попереднього циклу» [Add from a previous cycle] and «Вставити списком» [Paste a list] bring in ready questions.
   Both save the draft first.
5. Up to 60 questions. An empty question or a rule that is not met is marked in its row, and nothing is saved until it is
   fixed. Two questions with the same text only give a warning.

A cycle with no question cannot be launched.

**Form templates** («Шаблони форм», on the list of cycles). «Зробити шаблоном» [Make a template] on this step
keeps the saved questions (types, roles, competencies, wordings) under a name. The templates page starts a new draft from
one, with free text switched on when a question needs it, and deletes a template. A template is a copy: later changes to
the cycle or to the new draft do not change it. It holds no people and no other settings.

«Попередній перегляд форми» shows the saved draft as each kind of reviewer sees it (self, manager, peers, direct
reports). Nothing can be sent or stored from the preview.

### Drafts of questions from AI

Shown only when the operator has switched it on (`SURVEYS_AI_QUESTIONS`). In «Форми» open «Запропонувати питання (ШІ)»
[Suggest questions], type a role name and up to 5 competencies, and press the button. Only these words and the language
go to the outside AI service: do not type names of people or of the company. The proposals join the list as ordinary
scored questions for every role, **not saved**: correct, delete and add, then save the draft. A failure or the daily
limit (20 requests) shows a message and keeps what you have typed.

## 3. Participants (step 3, «Учасники»)

«Кого оцінюємо?» [Whom do we review?] has four ways to choose people. They add up: a branch, then two departments, then
three names. Each one can also take people out of the choice.

| Choice | What it does |
|---|---|
| «Уся компанія» [The whole company] | everyone in the directory copy |
| «Блок» [Branch] | one manager and everyone below them at every level; the manager can be left out |
| «Відділи» [Departments] | one or more departments, with the number of people in each |
| «Окремі люди» [Single people] | search by name, or paste a list of work addresses or full names. A line that matches nobody, or more than one person, is listed back and never guessed |

1. Build the choice. «Буде додано: N» [Will be added] shows the number and the names.
2. Press «Додати до циклу» [Add to the cycle]. For each person the builder creates a self review, a review by their
   directory manager and a review by each direct report. Nobody is added twice, and managers you changed stay.
3. In the table below, tick people to remove them, or change one person's manager for this cycle only. The directory
   itself is not changed. A changed row shows «змінено для цього циклу» [changed for this cycle].
4. The table marks a group that stays below 3 people. Its figures will be hidden in the report.

**A second manager.** A person may have two managers. The directory holds one, who stays the «Керівник» [manager]. Under
«Змінити» [Change] in the person's row choose «Другий керівник» [second manager] and press «Зберегти другого керівника і
доступ» [Save the second manager and access]. The second one must be another person of the directory, not the reviewed
person, and must have no other place among that person's reviewers (nor the person among their peers). They answer the
manager's questions in the manager's wording. No direct-report row is made for them. Removing the first manager removes
the second one too.

**Who opens the report.** In the same place tick which managers will open the person's report: by default the manager
only; you may tick the second one too, instead, or neither. This is fixed at launch for every cycle, also for people with
one manager: nobody, HR included, can change or widen it afterwards. A person added after launch gets their directory
manager; a manager added later to somebody already under review does not get access. Both managers' scores are signed: the
report shows which of them gave which score, and their answers are never hidden by the group threshold. In the overall
average every manager answer counts as one answer, so **two managers weigh more than one**.

People can be removed only while the cycle is a draft. A manager change is refused when the new manager is already an
approved peer of that person, or the other way round: one person may not sit in two groups of the same report.

### Your own groups of people

«Групи» [Groups] (surveys_admin and surveys_hr) keeps named lists, for example the heads of departments: create one,
rename it, delete it, and tick its members in the directory. On step 3 of a **draft**, «Групи» › «Додати групу» [Add
group] adds the current members to the reviewees at once and says how many were added, how many were already there, and
who is no longer in the directory. Each group shows «Обрано N з M у цій групі» [Selected N of M in this group] with the
names still missing, counting both the people in the cycle and the current choice. «Усі керівники» [All managers] is a
ready group: everybody with at least one direct report in the directory; it is not stored.

The members are copied at that moment: changing or deleting a group never changes a cycle. Members are matched by the
person, not the address. A group gives no rights and appears in no report, export or progress page. Creating, changing,
deleting and using a group is audited with counts, without names. A group keeps the name of a member who has left the
directory until you remove them.

### Adding a directory reviewer

Use this to add a reviewer who is in the directory but not in the generated set. When everybody is already in the
cycle the button is off: use «Обрати колег для оцінки» [Choose peers] instead.

1. Under the participant count, pick the person being reviewed («Кого оцінюватимуть») and the extra reviewer.
2. Press «Додати рецензента» [Add reviewer]. The extra reviewer becomes an approved peer of that person.

It is refused («Не додано: …») when:

- the reviewer is already a participant;
- the person already has 6 peers;
- the pair is a duplicate;
- the reviewer is that person's manager or direct report in this cycle.

### Inviting somebody from outside the company (test and dev only)

«Запросити людину з-поза компанії» [Invite a person from outside], in a draft: pick who is reviewed, type the name and
the address. The guest answers as a peer, and each guest raises that person's peer threshold by one: with 2 guests the group
shows from 5 answers. They open the link from the mail, sign in with a one-time code sent to the same
address, agree to the terms and see only their own form. The link is also shown once to the admin who invites; the code
never is. An address of the company's own domain is refused. «Відкликати запрошення» [Withdraw the invitation] ends the access.
Real run mode has no guests.

The page «Співробітники» (surveys_admin and surveys_hr) lists the directory copy: name, email, department, manager,
the time of the last refresh and the mismatch list. Read only: fix people in the HR system.

## 4. Settings (step 4, «Налаштування»)

| Setting | Values | Default | Notes |
|---|---|---|---|
| «Дедлайн (за Києвом, необовʼязково)» [Deadline, Kyiv time, optional] | date and time | empty | must be in the future; respondents see it. In test and dev mode, with the [unlock service](operator-guide.md#unlock-service-test-and-dev) running, the cycle closes itself shortly after it; otherwise a person closes it |
| «Що менеджер бачить у звіті підлеглого» [What the manager sees in a report's report] | «Стислий звіт» [Summary] / «Повний звіт» [Full] | Summary | on this branch the summary is the figures without comments |
| «Як обираються колеги для оцінки» [How peers are chosen] | employee proposes, manager approves / «Колег обирає керівник» [The manager picks] / «Працівник пропонує, затверджує призначена людина» [A named person approves; pick them below] / «Колег призначає адміністратор» [The admin assigns peers] | employee proposes | see below |
| «Рівень доступу до звіту» [Report access level] | view / share / full | share | only narrows; download and print (the reviewed person too) exist only at full. Passing a report on exists only with `SURVEYS_SHARE_LINKS=1`; without it `share` is shown as «Перегляд за налаштуваннями» and `full` as «Перегляд і експорт»; see [roles.md](roles.md#report-access-levels) |
| «Блоки звіту» [Report blocks] (own page, link under the access level) | score table (always), radar, comparison with an earlier cycle, development tips, comments; each shown or not (the order does not apply to the CSV; a warning says so when comments are off while the form asks for them), in a chosen order | all, in this order | applies to the page, the print view and the CSV; locked at launch; copied with the cycle |
| «HR бачить коментарі» [HR sees comments] | on / off | off | |
| «Вільний текст (коментарі)» [Free text] | on / off | off | off: no comment fields, and an answer that carries comment text is rejected at aggregation. A real cycle cannot launch with it on: comments reach a report only rewritten by AI, which is not available for real cycles |
| «Зовнішній ШІ для перефразування коментарів» [Outside AI to paraphrase comments] | on / off | off | needs free text; the switch works in test mode, and in dev mode with `SURVEYS_AI_PROVIDER` set; elsewhere it is disabled with «Недоступно, поки не підтверджено умови обробки даних» [Unavailable until the data processing terms are confirmed] |

All settings, questions and participants are locked at launch, and the database enforces the lock. The form
shows respondents what the manager and HR will see.

### Reviewer selection mode

Changing the mode of a draft does not reset peers that are already approved; the setup page warns about them. Check the
lists before launch.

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

In every mode the list of reviewers is fixed at launch (one narrow exception below). Peers are added and approved while the cycle is a
draft; after launch nobody can add or approve one, not the manager and not an admin, and the database refuses it
too. The reason: the report decides which groups are large enough to show from the list as it is at
aggregation, so a late addition could open a group that was to stay hidden while only one or two of its people
are unknown. An approved peer cannot be removed either; a pending proposal can, and it takes no part. So before
launch: check the «Учасники» screen and get every proposal decided.

### Somebody was forgotten: «Додати людей» [Add people]

On the page of a launched cycle, until its deadline, an admin can add people. The screen shows what will happen
and asks you to type «ДОДАТИ». It cannot be undone.

- **A person who is not under review yet** (a new employee, or somebody left out): choose their manager, direct
  reports and peers. The self review is added by itself (not in a cycle
  made without self forms). The whole set goes in at once.
- **One more reviewer for a person already in the cycle**: the group they join (peers or direct reports) then needs
  one answer more to appear in the report. It can therefore hide a group that would have been shown, and it can
  never show one that would have been hidden. A manager can be added only where there is none.
- Outside reviewers cannot be added. Added people get the invitation mail, if mail is on. A new person's own
  reviews of others are added separately, one at a time.

In admin mode, once the cycle is launched the colleague page tells participants and managers that the administrator
chooses colleagues in this cycle.

A person has one «Керівник» [manager] row. A list that holds two (from an older copy) is an error on the launch page:
choose the manager again, then add the other person as the second manager.

## 5. Key holders and launch

Screen: «Запустити цикл» [Launch cycle] in step 4, or `/app/admin/cycles/<id>/launch`.

The page marks with `*` the holders who are rated in this cycle and asks once more when you choose one. It does not
refuse: but two holders together can technically open all answers, also about themselves.

Before launch, each future holder registers a key on «Ключ тримача» ([key-holder-guide.md](key-holder-guide.md)).
The pickers list only people who are in the directory, hold the key-holder right now, are not `surveys_admin` and
have an active, verified key.

1. Pick three different people for «Частина ключа 1/2/3» [Key part 1/2/3]. In dev mode the third may stay
   empty: then both holders are needed to open results (2 of 2).
2. Press «Запустити реальний цикл» [Launch real cycle] in real mode, or «Запустити тестовий цикл» [Launch test
   cycle]. A real launch cannot be undone.
3. Wait. Launch creates four signing keys and can take one to several minutes. Do not press the button twice. If
   the page ends in an error, wait a few minutes and open the launch page again.
4. The page then shows «Цикл запущено» [Cycle launched] and each holder's fingerprint. Holders compare it with
   their own key page.
5. **Real cycle only:** ask the holders to post the cycle code ([below](#the-cycle-code)).

A launch that is refused writes nothing:

| Reason | Message |
|---|---|
| real mode, setting off | «Реальні цикли вимкнено в налаштуваннях сервера» |
| test mode, the name does not start with `TEST` | «Лише для тестових циклів» |
| not 3 different holders (2 or 3 on dev) | «Потрібно три різні тримачі ключа.» / «Потрібно два різні тримачі ключа.» |
| a holder is a cycle admin | «Адміністратор опитувань не може бути тримачем ключа: …» |
| a holder is not in the directory, lacks the right or has no active key | «Серед обраних є людина, яку не можна призначити тримачем…» |
| two holders have the same key | «Двоє тримачів мають однаковий ключ…» |
| the server has no master key | «Запуск не налаштовано (немає майстер-ключа).» |
| the cycle has no question | «У циклі немає жодного питання…» |
| real cycle with outside AI on | «У циклі ввімкнено обробку коментарів зовнішнім ШІ…» |
| real cycle with free text or open questions | «Справжній цикл з коментарями чи відкритими питаннями поки не запускається…» |
| real cycle with no approved participant | «У циклі немає жодного затвердженого учасника…» |
| the named peer approver has left the directory | «Людини, яка затверджує колег, уже немає в довіднику…» |
| a stored holder key fails its integrity check | «Ключі тримачів не пройшли перевірку цілісності. Запуск скасовано.» (names no holder) |
| the cycle changed while the keys were made | «Налаштування циклу змінилися під час запуску…» |
| another cycle action held the lock too long | «Зараз виконується інша дія з циклами…» |
| directory or grants copy is stale | «Дані прав доступу застаріли…» |

For a real cycle the database checks the launch again when it is saved. A test cycle launches without the check on
participants: generate them first.

### The cycle code

A real cycle's respondents need a verification code. It proves their browser got the same keys as the holders saw.
The app, its mail and this admin screen never give it. The seated holders post it:
[key-holder-guide.md](key-holder-guide.md#the-cycle-code). Until one of them presses «Код оголошено» [Code
announced], neither the launch mail nor any reminder is sent, so make sure the code is posted soon after launch. Do not post or forward the code yourself.

In test and dev mode the form links carry the code, so respondents never paste it.

Before launch the page lists who has no manager among their reviewers, and who has fewer than 5 reviewers besides
themselves (and how many are missing). These are warnings: you can still launch, but after launch a forgotten person can be added
only by an admin on the «Додати людей» [Add people] page, and the group they join then needs one answer more.

The launch page also advises inviting at least 5 people to each anonymous group (a group needs 3 answers to appear).
It never blocks the launch.

## 6. During the cycle: progress, reminders, support

«Прогрес» [Progress], `/app/admin/progress` (admin and HR).

- While the cycle runs, the page shows only the overall band («0%», «1-49%», «50-99%», «100%»), the number
  of participants and a coarse "not started" count («0», «1-4», «5+»). It shows no per-person status.
- «Нагадати» [Remind] queues **one** reminder to the participants who still have an open form, for 10:00 Kyiv
  time on the next workday. Who has an open form is read when the mail is made and again when it is sent, and the
  mail says how many of the reader's own forms are left. (A pulse wave has no such flag: everyone asked is
  reminded.) Only one can be queued per cycle per day. A second press says «Нагадування на сьогодні
  вже в черзі…». The page never tells you how many people will get it or who has answered.
- The reviewer can take a declined form back while the cycle runs, also after the deadline.
- A form its reviewer declined gets no reminder. No page tells you which forms those are, and the progress figures
  treat them as not filled in.
- What a reminder does today: it creates a queued request. Mail goes out only if the operator runs the
  notification sender with a mode other than `off` and a configured notifier. With the default `off`,
  nothing is sent. The sender also mails all participants at launch (for a real cycle, after «Код оголошено»), and people with an open form on the days of the cycle's reminder schedule before the deadline, if one is set.
- Reminder schedule: step 4 of the builder («Налаштування»), a list of days before the deadline (0 is the deadline day itself; up to 6
  values from 0 to 30; default `2, 1`). It is set while the cycle is a draft and copied with the cycle. Each mail goes
  at 10:00 (Kyiv); a date on a weekend moves back to Friday. Nothing goes after the deadline, so a deadline earlier
  than 10:00 gets no mail on its own day.
- A reminder names the deadline as it is at the moment of sending (not shown once it has passed) and links to the
  reader's own list of forms on the home page.
- «Ваш звіт… доступний» [your report is available] goes once per publication, to the reviewed person only, at their
  current address. Nothing is sent for an unpublished report or to someone who has left.
- Lost ballot or "I answered but it says not done": HR uses «Допомога учасникам» (see
  [hr-guide.md](hr-guide.md#participant-support)).

## 7. Close the cycle

1. Open the cycle in «Цикли». When it is «Активний», a «Закрити цикл» [Close cycle] card appears below the
   builder.
2. Press it. The cycle becomes «Завершено» and its signing private keys are deleted. No new ballot can be
   issued. A form that is still open shows «Цикл закрито» [Cycle closed].
3. Optional: «Надіслати повідомлення про завершення» [Send the completion notice] queues one "cycle
   completed" mail to all participants, once per cycle. A second press says it is already queued or sent.

Close refuses a cycle that is not launched, and a cycle this run mode may not act on (in real mode, one that
was not launched as real).

## 8. Open the unlock window

Screen: «Відкриття результатів» [Opening results], `/app/unlock`.

A closed cycle appears here once the relay has written its close marker (within about 15 seconds after close,
while the relay runs).

1. If the card says «Очікує службового кроку перед відкриттям результатів» [Waiting for a service step], ask
   the operator to reshuffle the cycle's answers
   ([operator-guide.md](operator-guide.md#unlock-worker-and-reshuffle)).
2. Press «Відкрити вікно доступу до результатів» [Open the access window]. The window lasts 48 hours.
   In test and dev mode with the unlock service running, skip steps 1 and 3: the service does them. A cycle with test
   keys then has one button, «Відкрити результати» [Open results].
3. Where the unlock service serves real windows ([operator-guide.md](operator-guide.md#real-windows-without-an-operator)),
   skip this step and watch the page for a red warning. Otherwise ask the operator to start the unlock worker for the window id. The worker prints a short window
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

After this the card shows «результати відкрито» [results opened] and HR can publish (and calibrate, only when the
operator switched it on)
([hr-guide.md](hr-guide.md)).

## 10. Abandoning a cycle

In test and dev mode a launched or closed cycle whose results are not open yet can be cancelled from the portal
([below](#11-copy-rename-delete-cancel)). For a real cycle there is no button. A closed, not yet aggregated cycle is also abandoned:

- automatically, when the unlock worker starts and two of its holders reported a key leak;
- automatically on a test cycle, when two of its holders are no longer in the directory;
- on a real cycle whose holders are gone, only after the operator confirms it with a command
  ([operator-guide.md](operator-guide.md#a-real-cycle-whose-holders-are-gone)).

The answers are destroyed unread. The counts are published with the reason, and the trust page shows
«Цикл залишено: …» [Cycle abandoned]. A cycle that is still launched cannot be abandoned, and nothing can be
undone.

In step 3, «Які форми створити» [Which forms to create] chooses what «Додати до циклу» makes for the people you add: self review, manager, direct reports (all ticked by default). Peers are chosen separately. Without the self review the person is still reviewed, but gets no form about themselves.

To give such a person a self form later, while the cycle is a draft: remove them with «Прибрати з оцінюваних»
[Remove from the reviewed] (this also removes their manager, peers and reports) and add them again with the self
review ticked. After launch it cannot be done. A person added after launch gets no self form if the cycle has no
self forms at all.

## 11. Copy, rename, delete, cancel

| Action | When | What happens |
|---|---|---|
| «Копіювати цикл» [Copy the cycle] | any 360 cycle, any status | a new draft with the same questions and settings. Participants: none (default), the same reviewed people, or also their approved peers. People are carried over as they are in the source (a manager changed by hand stays, a removed row stays removed); whoever is no longer in the directory is left out and named on the next screen. Answers, keys, dates and reports are never copied |
| Export and load questions | export any cycle's questions; load into a draft | text (one question per line), CSV or JSON. A preview comes first, and nothing is saved while a line has an error |
| «Перейменувати» [Rename] | test and dev, before release | audited |
| «Змінити дедлайн» [Move the deadline] | test and dev, launched | to a future moment; people see the new date |
| «Відсунути дедлайн» [Move the deadline later] | real mode, a launched real 360 cycle | only later, not before tomorrow (Kyiv) and at most 180 days ahead, type the name to confirm; audited. People see the new date, reminders follow it, sent answers stay (kept browser copies: see the note below the table). The cycle still closes only by hand |
| «Видалити чернетку» [Delete the draft] | every run mode, a draft | type the name to confirm; cannot be undone |
| «Скасувати цикл» [Cancel the cycle] | test and dev, launched or closed, results not open | type the name and give a reason. The unlock service destroys the answers unread; only the counts stay |

Kept browser copies after a deadline move: a copy takes the new date the next time its owner opens a portal page,
signed in, in that browser. If a page without sign-in is opened there first, after the old date, the copy is removed
and that answer can no longer be changed from there.

A closed cycle cannot be reopened: its signing keys are gone. Copy it instead.

Archive: a published or cancelled cycle can be moved to «Архів» from the cycle list and brought back with
«Відновити». Only the list changes: nothing is deleted and reports stay readable. The list can be filtered by cycle
type.

## What an ordinary participant sees

«Цикли» → «Екрани учасника» [Participant screens] shows home, «Мої оцінювання», the form and the own report as a
person without any role sees them, with made-up people and figures. There is nothing to send there.

## Test cycles whose reports an upgrade removed

The upgrade that encrypted finished reports (migration 0095) deleted the reports of the test cycles finished before
it. Such a cycle says so on its page, on the results and reports pages and where its results were opened, and offers
no publication. A published one can be archived there. A closed, never published one cannot: the archive takes only
published and cancelled cycles, so it stays in the list.
