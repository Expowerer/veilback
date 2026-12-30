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

## Removing a colleague after the launch

When the cycle has the rule «Зміни після запуску», HR of its list asks for, or confirms, the removal of a colleague or
a direct report, and can take a confirmed removal back until the deadline. Each step takes two people, never the
reviewed person. A letter tells the people who can confirm. See
[admin-guide.md](admin-guide.md#removing-a-colleague-and-undoing-it).

## Stopping a cycle

A real cycle launched by mistake can be stopped before its deadline on «Зупинка опитування»: one HR person of its list
asks, with a reason, and another one of the list or the security owner confirms. It cannot be undone: the answers are
destroyed unread and there are no reports. Afterwards you can copy the cycle on the same page; an administrator then
takes the draft over. Details: [admin-guide.md](admin-guide.md#stopping-a-running-real-cycle).

## Originals of comments (pilot)

HR never reads them. Only people the security owner names for the cycle do, and nobody who has the HR or the survey
administrator right, or in that cycle answered, was reviewed or was a manager, also after a removal was undone.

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
- «Підсумкові оцінки» [Final scores];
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
Tab «Публікація й доступ» [Publication and access]. Admins see the tab; the list with names and states is for the HR list
of the cycle.

| State | Who reads the report |
|---|---|
| «Чекає перевірки» [Waiting for a check] | HR of the cycle's list only: the total, the competency scores and the level word; never the report about themselves or about a protected person |
| «Перевірено» [Checked] | the same; neither the person nor the recipients see it yet |
| «Відкрито працівнику» [Open to the employee], «Ознайомлено» [Read] | also the person and the recipients chosen before the launch, at the same moment |

The check is technical: HR does not have to read a report and writes no description in it. HR of the cycle's list sees which
reports have a topic of 3.0 or lower and may still mark them together with the others; the list stays in the order of names,
and nothing is marked for your own report or for a report about somebody from HR.

1. Mark a report from the list with «Позначити перевіреним» [Mark as checked], or tick several and press «Позначити вибрані
   перевіреними» [Mark the selected as checked]. «Зняти позначку» [Take the mark back] works until the report is opened.
   «Оцінки» [Scores] shows the figures HR may read.
2. Open one report with «Відкрити працівнику» [Open to the employee], or all checked ones with «Відкрити працівникам усі
   перевірені (N)» [Open all checked reports to the employees]. Only checked ones open; the page names the others. After
   opening nothing can be taken back.
3. HR outside the cycle's list sees no report by name and has two buttons for all reports together: «Позначити всі
   перевіреними» [Mark all as checked] and «Відкрити працівникам усі перевірені».

The cycle moves to «Опубліковано» only when every report is open; until then there is no heat map and no anonymous summary.
The report about somebody from HR is checked and opened by another person with the HR right: without one that report, and so
the whole cycle, cannot be finished (the list says whom to ask). A report that is never opened is removed after the retention
period, counted from the closing of the cycle. A score changed by hand after the mark takes the mark away.

After the opening the person may open their own report to one more reader for a limited time (see
[the respondent guide](respondent-guide.md#7-your-report)).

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

## The team report of managers

A manager opens it from «Моя команда» [My team] once reports of their direct reports are open to them. It is offered for
cycles created from this version on; `SURVEYS_TEAM_REPORTS=1` offers it for earlier cycles too and `0` switches it off
([operator-guide.md](operator-guide.md#settings)).

- **Introduction.** One plain text per cycle, shown to every manager at the top of the report: «Вступ до звіту команди»
  [Introduction to the team report], a link on the tab «Публікація й доступ» and on the cycle's settings page. HR writes it
  (in cycles with the current rules: the cycle's HR list) from the launch on; the administrator of the cycle at any time.
  Up to 2000 characters; an empty text shows nothing.
- **Table by type of review.** One row per person: manager, colleagues, direct reports (when anybody has a shown figure),
  self-review (for information only) and the total, which is the total of the personal report. A second table has the
  competencies. People are sorted by total, highest first; colours compare people within one column.
- **Empty cells.** No score, or a score the personal report hides. It stays empty, is never a zero and is not part of any
  average. A column has a team figure from 4 people (3 in cycles launched with the older rules).
- **The employee** does not see the median of the department on their own report, on screen, in print or in the file.
  Managers and HR see it on the reports they open.
- **Participation** (how many forms came in) is not on the team report: next to the figures of the single reports it could
  show how many people answered in a group that is hidden.

### Recommendations and the 1-2-1 summary in the list

With the rules of 0.1.20 the HR list of a cycle also sees, for each person, «Рекомендації внесено» [Recommendations
written] with the date from which the person sees them, never the text (you read a report's text only when the person opens
it to you), and «Самарі» [Summary]: the manager's link to the 1-2-1 summary (http or https only). The link is not shown for
your own report or for a report about somebody from HR. In a cycle launched before this
version HR sees only that a link is there: its managers were told so.

## Closing access to one report

On «Публікація й доступ», in «Доступ до опублікованих звітів» [Access to published reports], HR closes ONE published
report with a reason and opens it again with a reason. In a cycle with the current rules this is for the HR list of the
cycle. Nobody does it for the report about themselves.

While it is closed nobody reads it: not the person, the managers, anyone it was shared with or opened to, and not HR.
There is no page, print view, file or link of it, it is not in the lists, the team report, 9-box or the comparison with an
earlier cycle. The heat map, the department figures and the department median keep counting it, without a name, so that its
figures cannot be worked out by subtraction. Letters and 1-2-1 reminders about it stop; the letter that the report is available waits and goes after you
open it again. The list shows «Доступ закрито» [Access closed]. Every step is logged: who, when, why. While access to the
reports of the whole cycle is closed, single reports are left as they are.

## Problem reports

When the operator has set a support address (`SURVEYS_SUPPORT_CONTACT`), the report page has «Повідомити про проблему»
[Report a problem]. The support address gets a letter with the cycle name, the sender and their text, never scores or
comments, and whose report it was is not named. It opens no access: do not ask the sender to copy content of the report.
One person can send 3 letters in 24 hours, everybody together 30.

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

In a cycle under the new rules this file is the anonymous summary. If the cycle was launched with the switch «Файли»
[Files] and has the export level, the list of reports also offers «Звіти одним файлом» [Reports in one file] once all
reports are open: the total and the competency scores of the people whose scores you see. Each person sees that you made
a file of their report.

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

- peers and direct reports are shown only with at least 3 answers (more if ballots were re-issued); with the rule
  «Малі групи» their scores are shown from one answer (comments are not), and there is no list by name;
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

In cycles launched from 0.1.20 on the setting «Рекомендації у звіті» [Recommendations in the report] is off by default and is
fixed at the launch. With it on, topics with a score of 3.0 or lower get a draft from the approved texts of the library. The
direct manager checks, changes and saves it after the report is opened; only then does the person see it. HR does not see
the recommendations of others.

## Scores

Cycles launched from 0.1.20 on. Older reports keep their figures, one decimal and the older average.

1. The figure of a group in a topic (competency) is the mean of its question figures shown in the report. A question
   without a competency is a topic of its own.
2. A topic score is the weighted mean of manager, peers and direct reports. The self review stands beside it and never
   counts. A group that is hidden or was not asked is left out, of the sum and of the weights. Two managers are one group.
3. The total is the mean of the topic scores; the total of a group is the mean of its topic figures.
4. Nothing is rounded between the steps; only a shown figure is rounded, half up, to two decimals. Example: manager 5,
   three peers 3, 4 and 4 (shown as 3.67): 4.33 with weights 1 : 1, 4.56 with 2 : 1.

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
