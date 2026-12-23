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
   - mark the form as done, so it no longer shows as open;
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

## Publishing

Tab «Публікація й доступ» [Publication and access]. Admins see this tab; only HR can press its buttons.

1. Who opens each report as a manager was chosen by the administrator before the launch (step 3) and is shown under the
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
- with a second manager, each of the two is shown on their own and by name, and each answer counts once in the overall
  average, so two managers weigh more than one;
- a group with 5 or more answers also shows how far the answers agree.

When the person the report is about leaves the company (no longer in the directory), only HR can open it, also a
report published earlier: the manager loses access. The progress page marks such a person «Немає в довіднику».

## Heatmap

Screen: «Теплова карта й 9-box» [Heatmap and 9-box], `/app/heatmap`. HR and executives.

- Uses only a cycle with status «Опубліковано» (the whole cycle published).
- One row per department, as frozen into each report at publication.
- A department with fewer than 3 published reports is one row «замало даних» [too little data].
- A cell built from fewer than 3 shown averages is blank.
- There is no company total row.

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
