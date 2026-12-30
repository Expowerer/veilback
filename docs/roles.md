# Roles and rights

Rights come from **scopes** (grants copied from the host application) and from **relations** that need no
scope: being in the directory (employee), being someone's manager, being a participant of a cycle. The list of
scopes, where grants come from, how the copy is refreshed, what happens when it is stale and the rules no
grant overrides are all in [scopes-and-grants.md](scopes-and-grants.md).

## What each role can do

| Role | Screens | Can do |
|---|---|---|
| Employee (anyone in the directory) | «Головна» [Home], «Вхід і участь» [Sign-in and participation], «Мої оцінювання» [My reviews], «Обрати колег для оцінки», «Мій звіт» [My report], «Як захищена анонімність» [How anonymity is protected], «Акаунт» [Account] | answer own forms; propose and confirm own peers, 3 or more (not in admin-picks mode); read and acknowledge own released report; check own receipt |
| Manager (directory `manager_email` of someone) | «Моя команда» [My team], plus the employee screens | approve, remove or add peers for direct reports (until that person's list went out: at the launch, or later if it waited); see the reports of direct reports once HR has checked them; add the link to a 1-2-1 summary; after HR's check edit the recommendations (only this field) in the reports of direct reports, until the report is opened to the person; see the reports of direct reports once HR has checked them, and the team report («Звіт команди»: team score, people and topics, comparison with the previous cycle) made of them |
| Admin (`surveys_admin`) | «Цикли», «Прогрес», «Результати циклу» (publication tab only), «Відкриття результатів», «Система» [System] | create and set up cycles; move the deadline of a running cycle later; approve a waiting list of colleagues (never their own while they have a manager); (with `surveys_scores` as well) set the score weights and levels for later launches («Система»); launch and close; add people to a launched cycle; assign peers in admin-picks mode; fill in and approve the list of peers of any one person; correct a manager (never their own) and add a person by hand on «Співробітники»; open and cancel unlock windows; queue reminders and the "cycle closed" mail; get the reminder-day letter (a rough share, no names); close and reopen the access to a finished cycle's reports; delete an archived test cycle for good |
| HR (`surveys_hr`) | «Звіти 360°» [360 reports], «Прогрес», «Допомога учасникам», «Результати циклу», «Теплова карта й 9-box», «Відкриття результатів» (leak warnings only) | move the deadline of a running cycle later; approve a waiting list of colleagues (never their own while they have a manager); read a finished report first, describe it, mark it as checked, open it to the person (never about themselves); calibrate, recalibrate; name the manager who gets report access; set potential in the 9-box; queue reminders; mark a form done or re-issue a lost ballot; write and approve the texts of «Бібліотека рекомендацій» [Recommendation library]; match renamed competencies («Назви компетенцій»); edit the recommendations of a report before marking it as checked; see the heat map by people and the radar of a role |
| Executive (`surveys_exec`) | «Теплова карта й 9-box» | read the department heatmap and the 9-box counts |
| Security owner (`surveys_security`, never together with `surveys_admin` or `surveys_hr`) | «Система» (the anonymity rules only) | confirm or refuse, for real cycles, an [anonymity rule](anonymity.md#anonymity-rules-that-can-be-switched-on) that somebody else turned on |
| Pulse admin (`surveys_pulse`) | «Пульс: конструктор», «Пульс: результати», «Відкриття результатів» | create pulse series and waves; launch, close, change and delete their own waves; open the results of their own waves |
| Key holder (`surveys_key_holder`, never together with `surveys_admin` or `surveys_pulse`) | «Ключ тримача», «Код циклу», «Відкриття результатів» | create, verify and rotate a key file; report a leak; post the cycle code and record that it was posted; confirm a key share in an unlock window |

An administrator sees and manages only the cycles they created or were added to (from 0.1.20, see [the administrator guide](admin-guide.md#who-administers-a-cycle)). `surveys_scores` is a separate right beside `surveys_admin`: without it the weights and levels are read only, and «Правила анонімності» [Anonymity rules] is not shown. An administrator with `surveys_scores` turns those rules on and off.

A manager counts for the own list both in the directory and in the cycle.

Approving a list of colleagues and moving a deadline as administrator needs an administrator of that cycle; HR keeps its
right. A cycle is created only by a person of the directory. When nobody who administers a cycle holds the right any
more, its administrator reminders go to HR; a take-over keeps the earlier rows.

## What each role can see and cannot see

| Role | Sees | Never sees |
|---|---|---|
| Employee | own forms; own ballot state; own released report with comments; the published counts on the trust page | anyone's answers; who answered; another person's report |
| Manager | direct reports' reports that HR has checked (in a cycle launched before 0.1.20: released ones), and team figures made of those only: figures always, comments only if the cycle's manager view is «Повний звіт» [Full report] and the access level allows it; pending peer nominations of direct reports | individual answers; who answered; reports of people they do not manage at release time; reports of people who have left |
| Admin | cycle setup; all peer lists; one wide range of sent forms per cycle, counted once a day; the System screen | any answer; any report (the admin scope alone opens none); the 9-box and heatmap |
| HR | every finished report except the one about themselves before it is open (comments only if «HR бачить коментарі» [HR sees comments] is on and the access level allows); calibration table with names; the 9-box with names; the same range of sent forms as the admin; reviewees with no valid answers («немає відповідей») | any individual answer; which answer came from whom; who has answered, during the cycle and after it |
| Executive | department heatmap and 9-box **counts** only | names in the 9-box and on the heatmap; the radar of a role; a 9-box cell or a heatmap department with fewer than 3 people, or with one or two whose reports they cannot open; individual reports |
| Key holder | own key state; which open cycles need which key file; leak warnings for own cycles; during an unlock window, which slots have confirmed | answers; reports (the holder scope opens none); other holders' key files |

In a cycle launched with the new rules nobody gets a list of people by score (no people rows, no role radar, no
calibration table, no names in the 9-box, no potential), the department map needs 4 people and leaves HR staff out, and
the file of the cycle is that map. HR's check is technical: no general description and no recommendations are written.
The department median on a report needs 4 other people, and an assistant answers only about the person's own report. A manager's team report exists for cycles created from 0315 on, unless `SURVEYS_TEAM_REPORTS=0`.

## Comment summaries

In a cycle launched with free text nobody reads a single comment. The person and the recipients of the report read one
summary per competency; HR on the cycle's list reads it only when the cycle said so before its launch, and never for a
protected report ([anonymity.md](anonymity.md)).

## Who sees a report, in cycles launched from 0.1.20

These rules replace the report rows of the two tables above for such cycles.

| Who | When | What |
|---|---|---|
| The person | after the report is opened | their report |
| A chosen recipient (direct manager, second manager, named person) | when the report is opened | the report, at the cycle's access level |
| HR on the cycle's list, holding the HR right today | from the built report, never about themselves, never a protected person | total, competency scores and the level word only; every opening is logged |
| One HR person of the list, or the direct manager when no report of the person goes to them | only when the person opens their own report to them, for a limited time (90 days at most), and may take it back | the scores, radar and recommendations, never the comments as written and no comparison; an HR person also sees the summaries of comments when the cycle shows those to HR; no file, no passing on; every opening is shown to the person. An HR person or a protected person can choose only their direct manager |
| Any other HR or administrator | always | no score and no state of a report by name: one text for everybody, because a state or a missing name would tell about whom nobody answered. HR outside the list can mark and open all reports together, never one by name |
| Anybody | never | report links; calibration; a CSV of personal scores (but see the switch «Файли» below) |

A chosen recipient gets the report when it is opened to the person, never earlier. A recipient who leaves is not
replaced, and a new manager gets nothing.

The person who approves the choice is shown, on the launch card and in their letter, every manager who receives a report
and is not the direct manager in the directory, and a manager written by hand on «Співробітники» when an administrator of
the cycle wrote it or is that manager.

## Who answered what

Nobody can see who answered what, in any role:

- The ballot is blind-signed, so the server cannot link it to the person who asked for it.
- The answer is encrypted in the browser and sent to the relay without the session cookie.
- After aggregation the raw answers are deleted.

Limits are listed in [anonymity.md](anonymity.md).

## Lists of non-respondents

- **During the cycle** (status launched), nobody sees per-person status. The progress screen shows only the
  wide range above. The support screen finds a person's rows only by their exact full e-mail address, logs
  every lookup, and its result never says whether the form was done.
- **After close** the same: the progress screen keeps one wide range and shows nothing about one person, because a report
  says how many people of a group answered ([anonymity.md](anonymity.md#who-has-answered)). A person can set the "done" flag of
  their own form by hand with «Позначити виконаним» [Mark as done], and HR can set it from the support screen (not in
  cycles launched from 0.1.20 on); a form HR marked is not counted as sent.
- After aggregation, HR's calibration table lists reviewees who got no valid answer as «немає відповідей» [no
  answers]. This is about the person being reviewed, not about who answered.

While access to a cycle's reports is closed none of the roles above reads them (see «Close access» in admin-guide.md).
The same holds for one report that HR closed (hr-guide.md, «Closing access to one report»). Who closes and opens it: HR,
in a cycle with the current rules only the HR list of that cycle, never for the report about themselves. Whoever may open a
report page may send «Повідомити про проблему» from it.

## Report access levels

Each cycle has an access level («Рівень доступу до звіту» [Report access level]), set in the draft and locked
at launch. It only narrows the two older settings (manager view, HR sees comments):

| Level (UI) | Effect on this branch |
|---|---|
| «Лише перегляд у порталі» [View in the portal only] (`view`) | manager and HR see figures but no comments, whatever the other settings say |
| «Перегляд і передавання» [View and share] (`share`, default) | the manager-view and HR-comments settings apply as set |
| «Перегляд, передавання й експорт» [View, share and export] (`full`) | as `share`, and those who may open the report, the reviewed person included, can also export it (CSV, print view, print button) |

Two switches change the table above for cycles launched with them on (see [anonymity.md](anonymity.md)): «Файли» lets
a reader save or print what their page shows, at the level `full`; «Повний звіт для HR» gives the HR person a report was
opened to the summaries of the comments.

What the person sees on their own report is never narrowed. The answer form states the level before the person answers.
Downloading and printing exist only at `full`, also for the person the report is about; `view` also has no sharing. Below
`full` the page hides itself from the browser's print. That is a deterrent only: whoever can read a page can copy it or
take a screenshot.

## A person's own assistant

With `SURVEYS_ASSISTANT=1` and a cycle that allows it, any role may let their own assistant read the scores that role
sees on screen: never comments, never anything of a running cycle, and only at the `full` access level. Rights,
tools and limits: [assistant.md](assistant.md).

## Passing a report to another person

**Off by default.** It exists only when the deployment sets `SURVEYS_SHARE_LINKS=1`
([operator guide](operator-guide.md#settings)). While it is off there is no share section, a request to share is refused,
and a link made earlier does not open (the page says that links are off and nothing about whose report it was). Accesses
already given are kept and work again, until they expire, if the setting is turned on. The access levels keep their other
meaning, and their names change: `share` reads «Перегляд за налаштуваннями» [View as set] (the manager-view and
HR-comments settings apply, no download), `full` reads «Перегляд і експорт» [View and export].

With the setting on:

At the levels `share` and `full`, «Поділитися звітом» [Share the report] on a published report gives one named person from
the directory access to it. The reviewed person can share their own report; the manager with approved access can share a
direct report's. The recipient sees figures without comments, cannot export the report and cannot pass it on. The
reviewed person sees who has access and is told when the manager shares. Both the giver and the reviewed person can
take the access back. It ends by itself after 90 days, or when the recipient leaves the directory. Sharing, viewing by a
recipient and withdrawal are audited. This works in every run mode, for cycles launched on 0.1.6 or later: respondents of
earlier cycles were not told about it. The reviewed person also sees accesses that have ended.

## Letters and participation in cycles launched from 0.1.20 on

- Direct manager who receives a report: the 1-2-1 letter when the report is opened, adds the https link to its summary,
  reads it. The second manager has this only when there is no direct manager who can sign in (added by hand and not
  joined cannot); with neither, HR sees that there is no manager.
- Manager with people in the cycle: a short word when the own team (direct reports, at least 5 with forms to fill in) has
  sent 40% of its forms or fewer (no names, no numbers); inside the daily letter when the manager gets one that day.
- Named recipient who is not the manager: told that a report is available; no 1-2-1.
- HR or administrator: two statuses of a meeting (link there, confirmed) on the report page. HR of the cycle also sees the
  link in the list (not for their own report or for a report about somebody from HR).
- HR on the list of the cycle: after the close, «sent all forms / not all» by name; every opening is logged.
