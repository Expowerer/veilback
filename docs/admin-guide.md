# Admin guide: running a 360 cycle

For people with the `surveys_admin` scope. Every step below requires that scope unless a step says otherwise.

> Which cycles you can launch and act on depends on the run mode. In test and dev mode: test cycles (names starting
> with `TEST` in test mode, every cycle in dev mode). In real mode: real 360 cycles, if the operator has turned
> them on (`SURVEYS_REAL_CYCLES=1`). See [README.md](README.md#read-this-first-what-this-release-can-do).

Before you start, check «Система» [System] (see [operator-guide.md](operator-guide.md#the-system-screen)). If
the directory or grants copy is stale, every admin action is refused until the operator's sync job runs.

## Who administers a cycle

The administrator right lets a person create cycles. It shows and manages only the cycles that person created or was
added to. Another administrator's cycle is absent from every list and answers by its link like a cycle that does not
exist: setup, files, copies, preview, progress and reminders, unlock windows, results, lists of peers, the reminder-day
letter. The rights of HR, key holders, executives, the reviewed person and report recipients are unchanged, and a person
who also holds the HR right still sees the progress and the results of every cycle as HR.

- «Адміністратори циклу» [Cycle administrators] (on the setup and the manage page): the creator adds and removes others
  among the people who already hold the administrator right. Nobody gets a right by this. One administrator always stays.
- The creator left or lost the right: added administrators keep the cycle, and HR adds and removes them. With nobody left,
  every administrator sees one line with the name of the cycle and may take it over.
- A cycle made before this version has no recorded creator: every administrator sees it until one of them takes it over.
- Every change is recorded with who and when.
- A pulse series is shared: its page lists the reader's own waves. Deleting a series needs all of its waves.

## 1. Create a cycle

Screen: «Цикли» [Cycles], `/app/admin/cycles`.

1. In the «Новий цикл» [New cycle] card, type a «Назва циклу» [Cycle name], up to 200 characters.
   For a test cycle in test mode the name must start with `TEST`.
2. Press «Створити цикл» [Create cycle]. The cycle opens on its page with status «Чернетка»
   [Draft].

The page of a cycle has the stage line, one next action and the tabs «Питання» [Questions], «Люди» [People],
«Налаштування» [Settings], «Хід» [Progress] and «Звіти» [Reports]; the last two open after the launch. Changes in «Питання» and
«Налаштування» are kept when you press «Зберегти» [Save]. «Люди» saves each action at once, but only when nothing is waiting
to be saved: otherwise the page asks you to press «Зберегти» first.

Intro text (optional, up to 4000 characters): the purpose of the survey, instructions and how the feedback will be
used. A reviewer sees it above the first question, with the paragraphs as typed. It is copied with the cycle and
cannot be changed after launch.

## 2. Questions (the «Питання» tab)

1. Press «+ Додати питання» [Add a question] and pick a type: «Оцінка 1–5» [Score 1-5], «Оцінка 1–5 з коментарем» [Score
   with a comment] or «Відкрите питання» [Open question, no score]. The type can be changed later in the row.
2. Type the text (up to 500 characters) and tick who answers it («Хто відповідає»); every role needs at least one
   question. Under «Інші формулювання для ролей» [Other wordings for roles] a question can have its own text for the self
   review, the manager and direct reports. It stays one question in the report.
   A row can also name a **competency** («Компетенція»): questions with the same name stand together in the form and the
   report, the rest follow under «Інші питання» [Other questions]. **Required** («Обовʼязкове»): a reviewer cannot send
   without a score or «Не можу оцінити» [cannot rate], or, for an open question, without text. A comment box beside a
   score stays optional. Only the reviewer's browser checks this: the server cannot read an answer.
3. Comments and open questions need free text (the «Налаштування» tab). If it is off, the page offers to switch it on with one press.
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

Shown only when the operator has switched it on (`SURVEYS_AI_QUESTIONS`). In «Питання» open «Запропонувати питання (ШІ)»
[Suggest questions], type a role name and up to 5 competencies, and press the button. Only these words and the language
go to the outside AI service: do not type names of people or of the company. The proposals join the list as ordinary
scored questions for every role, **not saved**: correct, delete and add, then save the draft. A failure or the daily
limit (20 requests) shows a message and keeps what you have typed.

## 3. Participants (the «Люди» tab)

The table of the cycle comes first; «Додати людей» [Add people] above it opens while nobody is there. «Кого оцінюємо?» [Whom do we review?] has four ways to choose people. They add up: a branch, then two departments, then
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
4. The table marks a group that stays below 3 people. Its figures will be hidden in the report (with the rule
   «Малі групи» the scores of colleagues and direct reports are shown, and can be guessed).

**A second manager.** A person may have two managers. The directory holds one, who stays the «Керівник» [manager]. Under
«Змінити» [Change] in the person's row choose «Другий керівник» [second manager] and press «Зберегти другого керівника і
доступ» [Save the second manager and access]. The second one must be another person of the directory, not the reviewed
person, and must have no other place among that person's reviewers (nor the person among their peers). They answer the
manager's questions in the manager's wording. No direct-report row is made for them. Removing the first manager removes
the second one too.

**Who opens the report.** In the same place tick which managers will open the person's report: by default the manager
only; you may tick the second one too, instead, or neither. This is fixed at launch for every cycle, also for people with
one manager: nobody, HR included, can change or widen it afterwards. In a cycle launched before 0.1.20 a person added after
launch gets their directory manager; from 0.1.20 on the report about a person added later goes to that person only (HR on
the list of the cycle sees its scores, as for any report that is not protected). A manager added later to somebody already
under review does not get access. Both managers' scores are signed: the
report shows which of them gave which score, and their answers are never hidden by the group threshold. In the
score the two are one group, the mean of both (in cycles launched before 0.1.20 every manager answer counted on its
own, so two managers weighed more than one).

People can be removed only while the cycle is a draft. A manager change is refused when the new manager is already an
approved peer of that person, or the other way round: one person may not sit in two groups of the same report.

### Your own groups of people

«Групи» [Groups] (surveys_admin and surveys_hr) keeps named lists, for example the heads of departments: create one,
rename it, delete it, and tick its members in the directory. On the «Люди» tab of a **draft**, «Групи» › «Додати групу» [Add
group] adds the current members to the reviewees at once and says how many were added, how many were already there, and
who is no longer in the directory. Each group shows «Обрано N з M у цій групі» [Selected N of M in this group] with the
names still missing, counting both the people in the cycle and the current choice. «Усі керівники» [All managers] is a
ready group: everybody with at least one direct report in the directory; it is not stored.

The members are copied at that moment: changing or deleting a group never changes a cycle. Members are matched by the
person, not the address. A group gives no rights and appears in no report, export or progress page. Creating, changing,
deleting and using a group is audited with counts, without names. A group keeps the name of a member who has left the
directory until you remove them.

### Recommendation texts

The library of recommendations is HR's ([hr-guide.md](hr-guide.md#library-of-recommendations)); the admin scope alone does
not open it. A text is matched by the competency name of the question, so keep the names the same from cycle to cycle.
Reports show these texts in the block «Поради для розвитку»; switch it off in the draft and the cycle has none.

### Renamed competencies

«Назви компетенцій» [Competency names] (surveys_hr only) says which new name matches an old one. Reports of two cycles
are compared by competency, and without a match a renamed one counts as new. Both names are picked from the forms of
all cycles, drafts included. An old name has one match; matches can follow each other (A to B, later B to C), a circle is
refused. The page marks a match that leads nowhere (the draft with that name was deleted) and one where a single form
has two names that now mean the same: in that cycle the competency is not compared. «Скасувати» [Cancel] withdraws a
match and «Повернути» [Put back] restores it; who and when stays on the page and in the audit journal. Scores, forms and
reports never change.

### Adding a directory reviewer

Use this to add a reviewer who is in the directory but not in the generated set. When everybody is already in the
cycle the button is off: use «Обрати колег для оцінки» [Choose peers] instead.

1. Under the participant count, pick the person being reviewed («Кого оцінюватимуть») and the extra reviewer.
2. Press «Додати рецензента» [Add reviewer]. The extra reviewer becomes an approved peer of that person.

It is refused («Не додано: …») when:

- the reviewer is already a participant;
- the person already has 50 peers (a technical limit);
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
access state, people who left, the time of the last refresh and the mismatch list. People are changed in the HR system.
Two things an admin can do here; both outlast every refresh, are marked in the table and audited, and never go back to the
HR system:

- **Correct a manager** («Змінити» [Change]): for new cycles. Launched cycles and finished reports keep their manager: the new one opens none
  of the person's earlier reports, the earlier one loses none. A draft the person is already in keeps its manager too:
  change it on the «Люди» tab. Nobody corrects their own manager or undoes such a correction: another administrator
  does it. «Прибрати виправлення» [Remove the correction] goes back to the HR system's manager. If the
  chosen manager leaves, the HR system's one counts again.
- **Add a person by hand** (work email, name, manager): for somebody the HR system does not have yet. The address must be on a
  domain the directory already uses. They can be put into a cycle, but **cannot sign in** until the HR system has a record with the
  same address; the two are then one person, with the HR system's name and manager. No mail is sent, also none about a cycle. The «Люди» tab and the launch page name such
  reviewers: they cannot answer. If the HR system's record for that address belongs to **another** person (somebody who
  left and came back, a used address), the two are not joined: the mismatch list names the address until you look.

The access column says «Приєднався(лась)» [Joined], «Ще не входив(ла)» [Has not signed in yet], «У довіднику» [In the
directory] or, for people who left, «Деактивовано» [Deactivated]. «In the directory» means that the page does not say
whether the person has signed in: for everybody while any cycle or pulse wave is running, and always for people who were
once asked to answer, since «never signed in» would name them as not having answered. The mismatch list leaves
them out of «never signed in» by the same rule. The state is as of the last refresh.

## 4. Settings (the «Налаштування» tab)

| Setting | Values | Default | Notes |
|---|---|---|---|
| «Дедлайн (за Києвом)» [Deadline, Kyiv time] | date and time | empty | a 360 cycle is not launched without it; answers are refused after it; must be in the future; respondents see it. In test and dev mode, with the [unlock service](operator-guide.md#unlock-service-test-and-dev) running, the cycle closes itself shortly after it; otherwise a person closes it |
| «Що менеджер бачить у звіті підлеглого» [What the manager sees in a report's report] | «Стислий звіт» [Summary] / «Повний звіт» [Full] | Summary | on this branch the summary is the figures without comments |
| «Як обираються колеги для оцінки» [How peers are chosen] | employee proposes, manager approves / «Колег обирає керівник» [The manager picks] / «Працівник пропонує, затверджує призначена людина» [A named person approves; pick them below] / «Колег призначає адміністратор» [The admin assigns peers] | employee proposes | see below |
| «Рівень доступу до звіту» [Report access level] | view / share / full | share | only narrows; download and print (the reviewed person too) exist only at full. Passing a report on exists only with `SURVEYS_SHARE_LINKS=1`; without it `share` is shown as «Перегляд за налаштуваннями» and `full` as «Перегляд і експорт»; see [roles.md](roles.md#report-access-levels) |
| «Блоки звіту» [Report blocks] (own page, link under the access level) | score table (always), radar, comparison with an earlier cycle, development tips, comments; each shown or not (the order does not apply to the CSV; a warning says so when comments are off while the form asks for them), in a chosen order | all, in this order | applies to the page, the print view and the CSV; locked at launch; copied with the cycle |
| «Теми звіту» [Topics of the report] (same page) | a topic name per question | as in the form | the competency of the question, so renaming or regrouping changes how scores are made; draft only, not saved if the questions changed meanwhile |
| «Просити працівника підтвердити ознайомлення зі звітом» [Ask the employee to confirm reading the report] (same page) | on, off | on | off: no button and no «Ознайомлено» state; locked at launch; copied with the cycle |
| «HR бачить коментарі» [HR sees comments] | on / off | off | |
| «Вільний текст (коментарі)» [Free text] | on / off | off | off: no comment fields, and an answer that carries comment text is rejected at aggregation. A real cycle cannot launch with it on: comments reach a report only rewritten by AI, which is not available for real cycles |
| «Зовнішній ШІ для перефразування коментарів» [Outside AI to paraphrase comments] | on / off | off | needs free text; the switch works in test mode, and in dev mode with `SURVEYS_AI_PROVIDER` set; elsewhere it is disabled with «Недоступно, поки не підтверджено умови обробки даних» [Unavailable until the data processing terms are confirmed] |

All settings, questions and participants are locked at launch, and the database enforces the lock. The form
shows respondents what the manager and HR will see.

### Anonymity rules (switches)

«Система» → «Правила анонімності» [System, Anonymity rules] lists the rules that can be switched on; what each changes is in [anonymity.md](anonymity.md#anonymity-rules-that-can-be-switched-on). Turning one on or off needs `surveys_admin` and `surveys_scores`. For a real cycle, a person with `surveys_security` then presses «Підтверджую» [I confirm] on the same page. The launch page lists the rules the cycle will start with. If a rule that is on is not confirmed, a real launch is refused and names it: ask for the confirmation or turn the rule off. A launched cycle keeps what it started with. Also for a real cycle: at most one of the three key holders may hold `surveys_hr`.

### Forms that go out together and form types

How forms are sent is one setting of the installation, «Система» → «Як надсилаються форми» [System, How forms are sent]; only an administrator who also holds the right `surveys_scores` sees and changes it, and every change is logged (`send_mode_log`). A cycle keeps the value it was created with. «Усе разом після погодження» [Everything together after approval] is the default: the self, manager and direct-report
forms about a person wait until their list of colleagues is approved, by the manager named in the cycle, by HR, or (in
admin-picks mode) by an administrator or HR. Nobody approves their own list while they have a manager, in the directory or in the cycle. An empty list may
be approved. With the other value, the self, manager and direct-report forms go out at the launch and only colleagues wait. The launch page says which way the cycle sends. A role that no question is asked for gets no form; the launch page names it. «Додати підлеглого» adds a
direct report by hand.

**Comment summaries.** In a cycle launched with free text no single comment is shown. With the outside AI on as well, a
comment field stands under every scale question that has a competency, for peers and direct reports only, and the report
shows one summary per competency when at least 3 different people wrote a text of five words or more and at least 4
peer and report forms were given out about the person ([anonymity.md](anonymity.md)). If the outside service fails or a
limit of requests is used up at the opening, or the outside service has no key, the results are not opened, nothing is
destroyed, and the opening is repeated later. While the service that opens the reports says that it has no key, such a
cycle is not launched either: have the key set, or turn free text off. With the AI off
there are no fields. Open questions without a competency are not asked; the launch page lists what gets no field.
«HR бачить узагальнення коментарів» [HR sees the comment summaries] is off by default and fixed at the launch. A real
cycle still cannot launch with free text on.

### Reviewer selection mode

Changing the mode of a draft does not reset peers that are already approved; the setup page warns about them. Check the
lists before launch.

- **Employee proposes, manager approves** (default): each participant proposes 3 or more peers on «Обрати колег
  для оцінки». Their directory manager approves, removes or adds peers. The admin sees every list and can do
  the same for anyone.
- **Admin assigns** («Колег призначає адміністратор»): only an admin adds peers, on the same screen, under
  «Усі списки циклу» [All lists of the cycle]. The rows are approved at once. Employees and managers see
  «У цьому циклі колег для оцінки призначає адміністратор…» and cannot propose or approve.

  Limits in this mode:
  - fewer than 3 only shows a «менше 3 колег» [fewer than 3 peers] warning;
  - a peer group below the anonymity threshold of 3 is hidden in the report (with the rule «Малі групи» its scores
    are shown);
  - a peer may not be that person's manager or direct report in the cycle.

**The last cycle's peers are proposed.** When you add a person to a draft, their list gets the approved peers of their last
finished cycle as a proposal. People who left, outside reviewers and whoever is now the person's manager or direct report
are left out. The person removes, adds and presses «Підтвердити список» [Confirm the list]; until then, in the draft, the list
does not show up as waiting for the approver, and a manager or approver who did not work on it last time does not see its
names, also after the launch. Nobody is approved by this. Nothing is proposed where the manager or the administrator chooses, nor from a cycle
where an admin assigned the peers (the person never saw them), from a cycle you do not administer, and a test cycle is
never the source for a real one. A copy
of a cycle with its peers works the same way where people choose their own. A copy of a cycle where the admin assigned the
peers keeps them; if you then change how peers are chosen, they are removed.

**What a copy of a cycle takes.** «Копіювати цикл» [Copy cycle] with people adds them anew, as «Додати людей» [Add people]
does: managers and direct reports from the directory of today, self and manager forms ready, the last peers proposed.
The managers you changed or removed by hand in the copied cycle are changed the same way. The result names every manager
of the copied cycle that the copy does not have, and why. Other reviewers added or removed by hand are not carried over.
A manager changed by hand before version 0.1.20 carries no mark of it: the directory is used and the difference is named.
Access to reports, the HR list, recipients and approvals are never copied.

**A list is approved per person, also after the launch.** The self review and the forms of managers and direct reports go
out at the launch. The peers of one person get theirs together, when the whole list is approved:

- a list with every row approved at the launch goes out with it;
- a list with even one undecided proposal waits as a whole, also the peers approved before; so does an empty list, if you
  opened the choice of peers. Other people are not held up;
- until the deadline a waiting list can still be changed on «Обрати колег для оцінки»; its approver, or you for that one
  person, presses «Погодити весь список» [Approve the whole list]. All its peers get their forms and one letter then, and the list is
  closed for good. If you never opened the choice, only an admin can finish the waiting lists;
- a list that is still not approved at the deadline never goes out. So whoever approves gets one letter after the launch
  that lists wait and sees them on «Моя команда» [My team], also the empty and the unconfirmed ones; your letter on the
  reminder days says that lists wait (never whose or how many), and so does the «Закрити цикл» [Close cycle] card;
- nobody approves their own list, an administrator with a manager included: the approver or another administrator does.
  An administrator without a manager may, except where a named person approves.

A list with fewer than 3 peers gives a warning and can go on: the group is then not shown in the report (with the rule
«Малі групи» its scores are shown and can be guessed; the warning says so). Who put the list
together and who approved it (manager, named approver or administrator) is stored and shown. Cycles launched before 0.1.20 keep their
behaviour: undecided proposals take no part in them.

Once its forms went out, a list is fixed (one narrow exception below): nobody can add, approve or remove a peer, and the
database refuses it too. The reason: a late addition could open a group that was to stay hidden while only one or two of its
people are unknown. See «Peers approved after the launch» in [anonymity.md](anonymity.md).

### Removing a colleague, and undoing it

With the rule «Зміни після запуску» [Changes after launch] on for the cycle, a colleague or a direct report can be
taken off a launched list, or a wrong form cancelled, until the deadline. One person asks with a reason (the reviewee's
manager, HR of the cycle's list, or the person who approves the list) and another confirms (the manager, HR of the
list, or the additional approver). The reviewed person does neither, and an administrator of the cycle has no right
as such. A confirmed removal can be taken back until the deadline, again by two people; the form then works as
before, and the group keeps the ordinary threshold of 3. What is and is not shown:
[anonymity.md](anonymity.md#changes-after-launch).

### Somebody was forgotten: «Додати людей» [Add people]

On the page of a launched cycle, until its deadline, an admin can add people. The screen shows what will happen
and asks you to type «ДОДАТИ». It cannot be undone.

- **A person who is not under review yet** (a new employee, or somebody left out): choose their manager, direct
  reports and peers. The self review is added by itself (not in a cycle
  made without self forms). The whole set goes in at once.
- **One more reviewer for a person already in the cycle**: the group they join (peers or direct reports) then needs
  one answer more to appear in the report. It can therefore hide a group that would have been shown, and it can
  never show one that would have been hidden. A manager can be added only where there is none. A peer cannot be added this
  way while the person's list still waits for approval: add them to the list.
- Outside reviewers cannot be added. Added people get the invitation mail, if mail is on. A new person's own
  reviews of others are added separately, one at a time.

In admin mode, once the cycle is launched the colleague page tells participants and managers that the administrator
chooses colleagues in this cycle.

A person has one «Керівник» [manager] row. A list that holds two (from an older copy) is an error on the launch page:
choose the manager again, then add the other person as the second manager.

## 5. Key holders and launch

Screen: «Запустити цикл» [Launch cycle] on the «Налаштування» tab, the next action of the cycle, or `/app/admin/cycles/<id>/launch`.

A 360 cycle is not launched without a deadline. Addresses in `SURVEYS_SYSTEM_PEOPLE` are not offered as key holders.

### Who sees a report (before the launch)

The launch page links to «Хто бачить звіт» [Who sees a report], `/app/admin/cycles/<id>/access`. All of it is fixed at
launch, and the launch is refused while something is undecided:

- which people with the HR right see reports, or «nobody», and the person of the directory who approved that choice
  (never yourself). At the launch that person gets one letter: the cycle, who launched it, the HR list, every other named
  recipient with the number of reports (the reviewed person is named only where it is one report), and every protected
  person whose manager row is not held by their manager of the directory. The launch page shows the same before the launch.
  You cannot add yourself as a named recipient; if you put yourself on the HR list, the page and the letter say so. The
  cycle journal keeps the chosen person keys, old and new;
- for every person, who receives the report: the direct manager, the second manager, named people from the directory,
  or nobody. Nothing is ticked beforehand; one button ticks the direct manager for everybody;
- extra protected people. The HR list and everybody who holds the HR right at launch are protected without it: their
  report goes only to them and, if chosen, to their direct manager, after it is opened.

A question without a competency is not shown to HR; the page names such questions. A person added after the launch has
no recipients.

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
| somebody under review has no form at all: no self review, manager, direct report or approved list of peers | «Когось із оцінюваних немає кому оцінити…» (the page names them) |
| the named peer approver has left the directory | «Людини, яка затверджує колег, уже немає в довіднику…» |
| a stored holder key fails its integrity check | «Ключі тримачів не пройшли перевірку цілісності. Запуск скасовано.» (names no holder) |
| the cycle changed while the keys were made | «Налаштування циклу змінилися під час запуску…» |
| another cycle action held the lock too long | «Зараз виконується інша дія з циклами…» |
| directory or grants copy is stale | «Дані прав доступу застаріли…» |

The launch page also warns, without refusing, when reviewers were added by hand (they cannot answer) and when nobody with
the HR right is outside the reviewed people: nobody checks the report about themselves, so the report of the only person
of HR would stay closed. Ask whoever grants access for one more person with that right; it can be done after the launch.

For a real cycle the database checks the launch again when it is saved. A test cycle launches without the check on
participants: generate them first.

### Weights and levels of the scores

Changing them needs the separate right `surveys_scores` beside `surveys_admin`. The upgrade grants it to nobody: until the host grants it, the values are read only.

«Налаштування оцінювання» [Scoring settings], a button on the list of cycles, section «Оцінки у звітах» [Scores in reports]: one setting for the installation. Weights of manager, peers
and direct reports are whole numbers from 0 to 10, not all 0 (1 : 1 : 1 at first); levels start at 3.01 (medium) and 4.00
(high). A cycle takes the values that hold at the moment of its launch, the launch page shows them, and nothing changes
them afterwards. The page names who made the last change. How a score is made: [hr-guide.md](hr-guide.md#scores).

Cycles launched with the new rules count exactly (only the shown figure is rounded), have no list of people by score,
leave the reports of HR staff out of every summary and offer HR an anonymous summary file (department averages, from 4
people) in place of the CSV of the cycle. The team report of managers is offered for cycles created from this version on (`SURVEYS_TEAM_REPORTS=1`: all, `0`: none);
its introduction text is under «Вступ до звіту команди» on the cycle's settings page.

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

- The page shows who was asked to answer and one wide range of the forms sent: «Менше половини» [Less than half] or
  «Близько половини або більше» [About half or more]. It is counted once a day at 09:00 Kyiv, first on the morning after the
  launch, from the forms given out at the launch: people added later and outside reviewers do not change it. With fewer than
  10 people, or one person holding more than a quarter of the forms, there is no range. Nobody's own state is shown, also
  after the close. Why: [anonymity.md](anonymity.md#who-has-answered).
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
  nothing is sent. The sender also mails all participants at launch (for a real cycle, after «Код оголошено»), and people with an open form on the days of the cycle's reminder schedule, if a deadline is set.
- Reminder schedule: the «Налаштування» tab. A new cycle starts with four: the middle of the cycle, 3 days before
  the deadline, the deadline day, and the next working day (only while the cycle is still open). You can change the list
  of days before the deadline (0 is the deadline day; up to 6 values from 0 to 30) and switch the other two off. It is set
  while the cycle is a draft and copied with the cycle; cycles and drafts made before 0.1.20 keep what they had. Each mail
  goes at 10:00 (Kyiv) on a working day: a weekend date moves back to Friday, the day after the deadline on to Monday. A
  deadline earlier than 10:00 gets no mail on its own day. If the deadline moves, the reminders still ahead move with it;
  the one in the middle is not repeated.
- A person gets at most **one** reminder letter a day over all cycles; it lists the cycles. Whoever gets the
  first letter about a cycle today (their list of peers was approved after the launch, or they were added) is reminded of it
  from the next reminder day on.
- With «У ці дні надсилати короткий лист адміністраторам» on (the default of a new cycle) every surveys administrator gets a short
  letter on the scheduled days: "less than half" or "about half or more" of the forms, and no share at all when fewer than
  10 people take part. It has no names and no numbers, and it comes whatever the state is, also when nobody or everybody
  has answered.
- A reminder names the deadline as it is at the moment of sending (not shown once it has passed) and links to the
  reader's own list of forms on the home page.
- «Ваш звіт… доступний» [your report is available] goes once per publication, to the reviewed person only, at their
  current address. Nothing is sent for an unpublished report or to someone who has left.
- Lost ballot or "I answered but it says not done": HR uses «Допомога учасникам» (see
  [hr-guide.md](hr-guide.md#participant-support)).

### Cycles launched from 0.1.20 on

- The share of sent forms is counted only halfway through the cycle and 3 days before the deadline (09:00 Kyiv), and once
  after the close: «40% або менше» or «Понад 40%». The base is the forms given out before the first count; declined ones
  are left out. No range with fewer than 10 people or one person holding more than a quarter of the forms. A moved deadline
  never repeats a count.
- On such a day a manager whose own team (direct reports) has sent 40% or less of the forms given to them to fill in gets
  one short letter at 10:00 without names or numbers; declined, cancelled and not yet given out forms do not count. A team
  with fewer than 5 people who have a form, or where one person holds more than 40% of the forms, gets none: there the
  letter itself would say who has not sent. Somebody who gets a reminder or another letter of the daily run that day finds
  it inside that one. The box in the reminder settings of the draft turns it off.
- The repeated reminder after a low score (setting «Нагадувати керівнику…» on the report blocks page, off by default)
  starts when a shown competency average is 3.0 or lower and goes every 3 working days (Monday to Friday; public holidays
  are not known to the app) or once a week, four letters at most, until the steps are done.
- «Choose your colleagues» goes once to each person while the choice is open and their list is empty; «approve the list»
  to whoever approves, an hour after the last change, at most once a day. A draft whose choice was opened before the
  upgrade sends nothing until it is closed and opened again.
- The reminder «on the next working day after the deadline» is sent only when the deadline was extended on the day of the
  old one or after it, on the first working day after the extension. An earlier extension only moves the planned reminders.
- The 1-2-1 letter goes when the report is opened, to the direct manager (to the second manager only when there is no
  direct one who can sign in: somebody added by hand who has not joined cannot); 10 working days from the later of the
  letter and the opening. The link must be https; `SURVEYS_SUMMARY_LINK_HOSTS` (comma-separated host names, empty = any)
  limits where it may lead.
- After the close and the destruction of the answers, a person on the HR list of the cycle sees on the progress page
  «Участь поіменно»: all forms sent or not all, by name. A person who was given one or two forms about other people is
  not shown, a declined form counts as not sent, there is
  no list under 10 people, and every opening is logged.

## 7. Close the cycle

After the deadline no form is accepted, so close the cycle then. To give more time, an administrator or HR moves the
deadline later on the cycle's «Керування» page (HR reaches it from «Допомога учасникам»); it moves for everybody. A sent
form is not opened again. For a person whose answer did not get through, HR can give access to that one form again on
«Допомога учасникам»: once, only before the deadline and only while the form has not arrived. The person fills it in
anew, and that group then needs one answer more to be shown.

1. Open the cycle in «Цикли». When it is «Триває збір», a «Закрити цикл» [Close cycle] card appears below the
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
   The button is hidden while the opening runs. It is back when the opening reports a problem, the service is silent,
   or 5 minutes have passed since the last confirmation.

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

- a peer or direct-report group with fewer than 3 answers is hidden (with the rule «Малі групи» only its comments, except
  for a group from which a form was cancelled after the launch: that one is hidden in full, as without the rule);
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
«Цикл залишено: …» [Cycle abandoned]. A cycle that is still launched cannot be abandoned this way, and nothing can be
undone.

### Stopping a running real cycle

A real cycle launched by mistake is stopped on «Зупинка опитування» [Stop a survey], before its deadline, by two
people. HR of the cycle's HR list asks, with a reason, and types the cycle's name. Another HR person of that list or
the holder of `surveys_security` confirms; never the person who asked, and nobody while viewing as somebody else. The
people who can confirm get one letter. Until the confirmation the cycle runs as before and the request can be taken
back. After it the cycle closes, nothing of it can be opened, the answers are destroyed unread, no number of answers
is published, and the invited people get one letter. It cannot be undone.

To start again, copy the stopped cycle: its administrator with «Копіювати цикл», or HR of its list on the same page.
A copy made by HR is a draft without an administrator: an administrator takes it over to set it up and launch it.

In «Додати людей», «Які форми створити» [Which forms to create] chooses what «Додати до циклу» makes for the people you add: self review, manager, direct reports (all ticked by default). Peers are chosen separately. Without the self review the person is still reviewed, but gets no form about themselves.

To give such a person a self form later, while the cycle is a draft: remove them with «Прибрати з оцінюваних»
[Remove from the reviewed] (done at once, with «Повернути» [Bring back] beside the news; this also removes their manager, peers and reports) and add them again with the self
review ticked. After launch it cannot be done. A person added after launch gets no self form if the cycle has no
self forms at all.

## 11. Copy, rename, delete, cancel

| Action | When | What happens |
|---|---|---|
| «Копіювати цикл» [Copy the cycle] | any 360 cycle, any status | a new draft with the same questions and settings. Participants: none (default), the same reviewed people, or also their approved peers (as a proposal where people choose their own; never somebody who is now the manager or a direct report). People are carried over as they are in the source (a manager changed by hand stays, a removed row stays removed); whoever is no longer in the directory is left out and named on the next screen. Answers, keys, dates and reports are never copied |
| Export and load questions | export any cycle's questions; load into a draft | text (one question per line), CSV or JSON. A preview comes first, and nothing is saved while a line has an error |
| «Перейменувати» [Rename] | test and dev, before release | audited |
| «Змінити дедлайн» [Move the deadline] | test and dev, launched | to a future moment; people see the new date |
| «Відсунути дедлайн» [Move the deadline later] | real mode, a launched real 360 cycle | only later, not before tomorrow (Kyiv) and at most 180 days ahead, type the name to confirm; audited. People see the new date, reminders follow it, sent answers stay (kept browser copies: see the note below the table). The cycle still closes only by hand |
| «Видалити чернетку» [Delete the draft] | every run mode, a draft | type the name to confirm; cannot be undone |
| «Видалити назавжди» [Delete for good] | every run mode, a published or cancelled test cycle (dry run) **in the archive**; a real cycle is never deleted | the page lists what is destroyed; type the name to confirm; cannot be undone. Reports, participants, questions, receipts, counts and whatever is left of answers and keys go; the audit rows stay for their usual period, with who deleted the cycle and when. Backups are not touched |
| «Скасувати цикл» [Cancel the cycle] | test and dev, launched or closed, results not open | type the name and give a reason. The unlock service destroys the answers unread; only the counts stay |

Kept browser copies after a deadline move: a copy takes the new date the next time its owner opens a portal page,
signed in, in that browser. If a page without sign-in is opened there first, after the old date, the copy is removed
and that answer can no longer be changed from there.

A closed cycle cannot be reopened: its signing keys are gone. Copy it instead.

Archive, closing the access to reports and deleting are three separate actions.

Archive: a published or cancelled cycle can be moved to «Архів» from the cycle list and brought back with
«Відновити». It only leaves the list of cycles: its reports stay readable for those who may read them, and links, mail
and report checks work as before. The list can be filtered by cycle type and shows new cycles first.

Close access: on the cycle's «Змінити або скасувати» page, «Доступ до звітів», an administrator closes a published or
cancelled cycle's reports with a reason, in every run mode, and can give the access back. Both are logged with who and
when. **While access is closed the reports are closed to everybody**, the reviewed person, their manager, the people a
report was shared with, HR and executives included. No report page, list, export, print view, shared link, heat map,
9-box, calibration table or assistant gives them, and each answers as for a report that is not there; the comparison
with an earlier cycle and the team average take no figures from it; mail saying a report is available is held and goes
out after the access is back, however late. Giving it back restores everything as it was: nothing is deleted and no
access or sharing setting is changed (a shared link's 90 days keep running meanwhile). Not affected: receipts, the
audit journal, the log of report openings, retention, and copying the cycle. A cycle that was in the archive before
this split stays closed after the upgrade, until an administrator gives the access back.

## What an ordinary participant sees

«Цикли» → «Екрани учасника» [Participant screens] shows home, «Мої оцінювання», the form and the own report as a
person without any role sees them, with made-up people and figures. There is nothing to send there.

## Test cycles whose reports an upgrade removed

The upgrade that encrypted finished reports (migration 0095) deleted the reports of the test cycles finished before
it. Such a cycle says so on its page, on the results and reports pages and where its results were opened, and offers
no publication. A published one can be archived there. A closed, never published one cannot: the archive takes only
published and cancelled cycles, so it stays in the list.
