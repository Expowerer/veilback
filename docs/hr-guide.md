# HR guide: results

For people with the `surveys_hr` scope. The heatmap and 9-box sections also apply to `surveys_exec`.

> Calibration and publication work on the cycles the run mode may act on: in real mode, cycles launched as real; in
> test and dev mode, test cycles (names starting with `TEST` in test mode, every cycle in dev mode).

If a respondent reports two different cycle codes, or a form that says the keys do not match the code, ask them not
to answer. Ask the key holders to compare the code on «Код циклу» with the posted link
([key-holder-guide.md](key-holder-guide.md#the-cycle-code)), and tell the operator. Confirm a code to the
respondent only after that.

Results exist only after the unlock worker has aggregated a closed cycle ([admin-guide.md](admin-guide.md#9-aggregation-and-destruction)).
From then on no raw answer exists. Every figure below comes from the aggregated report.

## Participant support

Screen: «Допомога учасникам» [Participant support], `/app/admin/support`. HR only, launched cycles only.

1. Pick the cycle and type the participant's **exact, full** work e-mail. There is no prefix search and no
   list. Every lookup is written to the audit journal.
2. For each of that person's forms you can:
   - mark the form as done, so it no longer shows as open (not in cycles launched from 0.1.20 on: there the action is
     refused);
   - re-issue a lost ballot. This works once per form, only if a ballot was issued and the form is not done.
     Each re-issue raises the anonymity threshold of that group by one at aggregation. The person is told by a notice
     on their home page and, if mail is on, by one mail (not for outside reviewers, so tell them yourself).
3. The answer is always the same neutral text, «Запит оброблено. Якщо дія була можлива, її виконано й
   записано в журнал.» [Request processed. If the action was possible, it was done and logged.] The screen
   never tells you whether the person had already answered.

## Calibration (off by default)

Changing a score by hand is **switched off** unless the operator sets `SURVEYS_MANUAL_SCORES=1`
([operator-guide.md](operator-guide.md#settings)). It works in test and dev mode only: real mode refuses to start
with it, and a real cycle never accepts a changed score. While it is off (always, for a real cycle):

- the tab is called «Оцінки» [Scores] and only shows the figures; there are no inputs, buttons or calibration hints,
  and a save request made by hand is refused;
- publication works as described below;
- a value changed while the switch was on **stays and stays in use**, always marked: «Після калібрування» [After
  calibration] in the report, its exports and the CSV of the cycle; the same mark under the figure in «Моя команда»
  and beside the name in the 9-box (HR view), with a note for those who see counts only. The heatmap and the summary
  are built from the per-question averages and never use a changed value.

Everything else in this section and in «Recalibration after publication» applies only while the switch is on.

Screen: «Результати циклу» [Cycle results] → «Калібрування» [Calibration], `/app/results?tab=cal`. HR only.

The table shows, per person:

- «Самооцінка» [Self];
- «Керівник» [Manager];
- «Колеги» [Peers];
- «Розрахована» [Calculated];
- «Після калібрування» [After calibration];
- «Причина зміни» [Reason for change].

A hidden group shows «-». A person with no valid answer is listed as «… (немає відповідей)» and has no report.

1. Pick a value from 1.0 to 5.0 in «Після калібрування», or leave «без змін» [unchanged].
2. Every changed value needs a reason, up to 200 characters. Picking the calculated value again counts as no
   calibration.
3. Press «Зберегти калібрування» [Save calibration]. Each save writes one audit row with the count of changes.

The calibrated value is shown to everyone who can open the report. The reason is shown only to HR, never to
the person or their manager.

## Checking and opening reports

For cycles launched from version 0.1.20 on. A cycle launched earlier keeps [one step](#publishing-a-cycle-launched-before-0120).
Tab «Публікація й доступ» [Publication and access]. Admins see the names and states; only HR sees the rest and presses
the buttons.

| State | Who reads the report |
|---|---|
| «Чекає перевірки» [Waiting for a check] | HR only (never the report about themselves), with the content HR has after publication |
| «Перевірено» [Checked] | also the managers chosen before the launch, on screen |
| «Відкрито працівнику» [Open to the employee], «Ознайомлено» [Read] | also the person. From here on files, sharing by link and the assistant work too |

1. Open a report from the list and read it. If you want, write a «Загальний опис» [General description]: plain text up
   to 4000 characters, shown at the top of the report to the managers and the person, never to a person who got the
   report by link. Empty = no such block. It is stored encrypted. Do not write who might have given an answer.
2. Press «Зберегти й позначити перевіреним» [Save and mark as checked]. The managers see the report at once. «Зняти
   позначку» [Take the mark back] works until the report is opened to the person: the managers lose it, and only then can
   the description and the recommendations be changed. If another person from HR saved a description while you were writing, yours is not saved:
   the page shows both, your text stays in the field, the recommendations you typed too.
3. Several at once: tick them in the list and press «Позначити вибрані перевіреними» [Mark the selected as checked].
   A report with a topic score of 3.0 or lower is highlighted and has no tick box: it is marked on its own page. So is a
   report with recommendations.
   In cycles launched from 0.1.20 on the list with names is for the HR list of the cycle. HR outside it has two buttons for
   all reports together: «Позначити всі перевіреними» [Mark all as checked] and «Відкрити працівникам усі перевірені».
4. Open one report, or all: «Відкрити працівникам усі перевірені (N)» [Open all checked reports to the employees]. Only
   checked ones open; the page names the others. After opening nothing can be taken back.

The cycle moves to «Опубліковано» only when every report is open; until then there is no heat map, 9-box, team average
or CSV of the cycle. A report about somebody from HR needs a second person with the HR right: without one that report,
and so the whole cycle, cannot be finished (the list says whom to ask). A report that is never opened is removed after the
retention period, counted from the closing of the cycle. A score changed by hand after the mark takes the mark away.

### The 1-2-1

When the first report of a manager's people is marked, the manager gets a letter: hold a 1-2-1 with each
person and add a link to its summary («Моя команда», or the report page; http or https only). Reports marked on a later
day bring one more letter, at most one a day; no letter names anybody. The person confirms the meeting with one click, once
their own report is open to them; they are told that a link is there, not what it is. Either of two managers may add or
replace the link. In cycles launched from 0.1.20 on the letter goes when the report is opened, not at the mark; it, the
task and the link belong to the direct manager; the second manager has them only when there is no direct manager who can
sign in (somebody added by hand who has not joined cannot). With neither, the list shows «Нікому провести 1-2-1» [Nobody to hold the 1-2-1].

The term is counted for each report: 10 working days from the letter, or from your mark if that came later (weekends are
left out, public holidays are not). After it a manager with that link still missing is reminded once. The list shows whose
step is next: the manager («Строк минув» [Overdue] means that the link is missing), HR («Звіт ще не відкрито працівнику» [The
report is not open to the employee yet]) or the person. «Нікому провести 1-2-1» [Nobody to hold the 1-2-1]: nobody is left to hold the meeting on the
portal, so the person is not asked to confirm one. Without mail switched on there is no letter and so no term.

## Publishing (a cycle launched before 0.1.20)

Tab «Публікація й доступ» [Publication and access]. Admins see this tab; only HR can press its buttons.

1. Who opens each report as a manager was chosen by the administrator before the launch (the «Люди» tab) and is shown under the
   status. It cannot be changed or widened. Only for a cycle launched before this version may you still type a manager
   e-mail in «керівник для доступу» [manager for access] and press «Задати» [Set] before publication (audited).
2. Publish one person with «Опублікувати» [Publish], or everyone with «Опублікувати весь цикл (N)» [Publish
   the whole cycle].
   - Publishing one by one leaves the cycle «Завершено».
   - Publishing the whole cycle moves it to «Опубліковано».
   - Publishing the whole cycle is refused until the cycle is aggregated.
3. If a chosen manager has left the company by publication, nobody replaces them. If they were the only one, among
   managers nobody opens the report; the person and HR still do.

The status column shows «Ще не опубліковано» [Not yet published], «Опубліковано» [Published] and
«Ознайомлено» [Acknowledged] once the person pressed «Ознайомився» [I have read it].

There is **no un-publish**. A published report is frozen.

### Calibration hints

Under the table, «Підказки для калібрування» [Calibration hints] puts each manager's average next to the company
average and marks a difference of 0.5 or more. Rules only, no AI; no score is changed.

- Only reports with exactly one assigned manager and a shown «Керівник» figure are counted.
- The company average is the average of all those figures in the cycle.
- A manager who rated fewer than 3 people is not listed; only the number of such managers is shown.

## How many people to invite

The screens where colleagues are chosen and the launch page advise inviting at least 5 people to each anonymous
group: a group appears in a report only with 3 answers, and not everyone answers. It is advice, nothing is blocked.

## CSV of the whole cycle

On the «Публікація й доступ» [Publication and access] tab, HR downloads one file for a published cycle
(«Завантажити CSV усього циклу»): one line per person and question, competency and total, with the figures HR sees
in each report. A hidden group has words instead of a number. No comments, no calibration reasons, no names of
reviewers. It needs the access level «Перегляд, передавання й експорт», like the export of one report (with report links off this level is called «Перегляд і експорт»). Each
download writes one audit row. It is not available while viewing as another person.

## Recalibration after publication

1. In «Калібрування», published rows are marked «опубліковано: зміна створить нову версію і потребує
   причини» [published: a change creates a new version and needs a reason].
2. Change the value and give a reason. The reason is mandatory for every change of a published report.
3. Press «Зберегти перекалібрування» [Save recalibration].

The database keeps the old version and makes the report version + 1. The person sees «оновлено <date>»
[updated]. Each save is audited. Recalibration still works when the whole cycle is «Опубліковано».

## Warning about too few answers

On the progress page of an open cycle you may see «У деяких групах відповідей може бути недостатньо для звіту. Подумайте
про продовження дедлайну.» [In some groups there may not be enough answers for a report. Consider extending the
deadline.] It is checked once a day, after 09:00 (Kyiv), from the first morning after the launch. It never says which
group, which person or how many. It appears when at least two groups are short, so **no warning does not promise that
every group will be in the reports**. A cycle with fewer than 5 anonymous groups shows no warning, only a sentence saying
why. No mail or chat message is sent about it. What it can and cannot reveal: [anonymity.md](anonymity.md#warning-about-too-few-answers).

## Who sees a published report

| Viewer | Figures | Comments |
|---|---|---|
| the person | yes | yes, always |
| the manager or managers chosen before the launch | yes | only if the manager view is «Повний звіт» and the access level is not «Лише перегляд у порталі» |
| HR | yes, every published report | only if «HR бачить коментарі» is on and the access level is not «Лише перегляд у порталі» |
| admin, executive, key holder (by that scope alone) | no | no |

A person who has left the company is shown as «Не працює в компанії» [No longer with the company], also when
they left after publication. Their manager loses access. Someone who had left by publication is left out of the
heatmap and 9-box. Someone who leaves after publication stays in both; the 9-box marks them «не працює в компанії».

Groups in every report:

- peers and direct reports are shown only with at least 3 answers (more if ballots were re-issued);
- a hidden group shows no number at all;
- the self review is always shown on its own;
- a single assigned manager is shown on their own;
- with a second manager, each of the two is shown on their own and by name; in the score they are one group;
- a group with 5 or more answers also shows how far the answers agree.

When the person the report is about leaves the company (no longer in the directory), only HR can open it, also a
report published earlier: the manager loses access. The progress page marks such a person «Немає в довіднику».

## Library of recommendations

«Бібліотека рекомендацій» [Recommendation library], `/app/admin/recommendations`, HR only. Each text has a competency
(named as in the form; case and spaces do not matter), a score range within 1.0-3.0, who was reviewed (employee,
manager, anyone) and who gave a low score (manager, peers, direct reports, anyone). One line is one action.

- A new text is a draft. Only a text with «Затверджено» [Approved] can be offered. Changing an approved text makes it a
  draft again. «Зняти затвердження» takes the approval back, «Прибрати з ужитку» retires a text; both can be undone, and
  nothing is deleted. The page of a text shows who did what and when.
- The list names the competencies from current forms that have no approved text.
- 15 starter texts come with the upgrade as drafts. Read, change and approve the ones you want.
- When several texts fit, the one for the person's role wins, then the one for the group that scored lowest, then the one
  with the narrower score range, then the newest approval. If none fits, nothing is offered.
- A hidden group is never taken into account: if only a hidden group scored low, the choice is made as if nobody in
  particular had.

### Recommendations in a report

In a cycle with the check step (launched from 0.1.20 on), the block «Поради для розвитку» holds your texts instead of the
built-in tips. If the block is switched off in the draft, the report has no recommendations.

1. On the page of a report that waits for a check, every topic with a shown score of 3.0 or lower has a field with the
   best approved text as a draft, or the mark «Немає відповідного тексту» [No matching text]. The comments on the topic
   that you may read stand under the field. A draft is in the language the person uses in the portal (Ukrainian if unknown).
2. Change it, write your own or clear the field, then save or mark the report as checked. «Загальна рекомендація» [General
   recommendation] is for a text that is not about one topic. From the first save on the report has its own encrypted copy:
   a later change in the library does not change it. A topic without a text stays open for a later one until you clear it.
3. After the mark you cannot change the texts; take the mark back to do so. The manager can («Змінити рекомендації» on the
   report page), nothing else, and only until you open the report to the person. You see who changed them and when in the
   list and on the report page; the report then says «Перевірив HR, потім змінив керівник». The mark stays.

After opening nobody changes them. They are in the report, the printed page and the CSV file; not in a report shared by
link and not in the assistant. A person counts as a manager when somebody in the cycle, or in the directory, reports to them.

## Scores

Cycles launched from 0.1.20 on. Older reports keep their figures, one decimal and the older average.

1. The figure of a group in a topic (competency) is the mean of its question figures shown in the report. A question
   without a competency is a topic of its own.
2. A topic score is the weighted mean of manager, peers and direct reports. The self review stands beside it and never
   counts. A group that is hidden or was not asked is left out, of the sum and of the weights. Two managers are one group.
3. The total is the mean of the topic scores; the total of a group is the mean of its topic figures.
4. Every step is rounded half up to two decimals, and the next one uses the rounded figure. Example: manager 5, three
   peers 3, 4 and 4 (3.67): 4.34 with weights 1 : 1, 4.56 with 2 : 1.

The topic scores and the total have a level (low, medium, high), a word with a colour. Weights and limits are those of
the moment of launch and stand under the table. «Медіана відділу» [Department median] is the median of the totals of the
other people of the department, only when at least 3 others have one (4 in cycles launched from 0.1.20 on). The comparison with an earlier cycle has no figures
when the formula or the weights differ, and says so. Otherwise it compares the topic scores, also of a competency that was
renamed (see «Назви компетенцій»); a competency only one of the reports has is «нова» [new] or «не оцінювалась» [not
rated]. The last row is the total over the common competencies, which can differ from the total of the report.

## Heatmap

Screen: «Теплова карта й 9-box» [Heatmap and 9-box], `/app/heatmap`. HR and executives.

- In cycles launched from 0.1.20 on a column is a topic, made of the topic scores of the reports; one decimal.
- Uses only a cycle with status «Опубліковано» (the whole cycle published).
- One row per department, as frozen into each report at publication.
- A department with fewer than 3 published reports is one row «замало даних» [too little data].
- A cell built from fewer than 3 shown averages is blank.
- For a reader who is not HR, a department or a cell with only one or two people whose reports they cannot open is blank too.
- There is no company total row.
- Colours: in cycles launched from 0.1.20 on, each of the five colours is about a fifth of the scores on that map, from
  «внизу» [bottom] to «вгорі» [top]. The same score can have another colour on another map. Equal scores share a colour.
  Older cycles have fixed limits.
- «Рядки: Люди» [Rows: people], HR only: one row per person with their topic scores and a link to the report. Opening it
  is logged for every person shown.
- Tab «Радар ролі» [Radar of a role], HR only: the mean topic scores of the people of one role next to those of
  everybody, from 3 people. There are no job titles in the directory: make a group in «Групи» for a role, or take the
  people with or without direct reports.

## Summary for management

Tab «Підсумок» [Summary] of the same screen, HR and executives. Made by rules from the figures the heatmap shows
and nothing else: participation (departments and published reports on the map), strongest and weakest
competencies, differences between departments. No AI, no names, no comments. A competency figure here is the mean
of the departments shown, each counted once; it is **not** the company average, which would give away hidden
departments.

## 9-box

Tab «9-box».

- **Result axis**: the calibrated value, or else the calculated overall score. High ≥ 4.0, medium ≥ 3.5,
  low below that.
- **Potential axis**: set by HR, per person, in the «Потенціал: задає HR» [Potential: set by HR] table
  («низький / середній / високий» [low / medium / high] or «не задано» [not set]).
- **Who sets it**: any `surveys_hr`. Executives and managers cannot.
- **When**: only when the whole cycle is «Опубліковано», and only for a published report of someone still in
  the company. The database repeats this check. Every set, change or clear is audited (that it happened and who did it; the value itself is stored only encrypted).
- **What HR sees**: names and counts in every cell.
- **What executives see**: counts only. A cell with fewer than 3 people shows «замало даних» and no number.
- **People without a potential** are not in the grid.
- The «Результат за реальними оцінками» [Result from real scores] list shows how many people are in each
  result band. A band under 3 is hidden. If only one band would be hidden, the smallest other band is hidden
  too, so the hidden one cannot be worked out from the total.

## Retention

The operator's daily retention purge deletes data after these periods (defaults; the operator can change
them, see [operator-guide.md](operator-guide.md#retention-purge)):

| Data | Kept for | Counted from |
|---|---|---|
| published reports, their old versions, shown comments, manager-access overrides | 1825 days (5 years) | publication |
| 9-box potential | as long as the report (deleted with it) | publication |
| receipt list | 90 days | aggregation |
| audit journal, reminder records | 365 days | the row's time |
| who was assigned and who got a ballot | 365 days | aggregation |
| ballot re-issue records | 365 days | aggregation |
| sign-in markers, saved language and own-group memberships of people who left | 365 days | the first purge run that finds them gone from the directory |

An unpublished report is never purged.
