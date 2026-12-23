# Roles and rights

Rights come from **scopes** (grants copied from the host application) and from **relations** that need no
scope: being in the directory (employee), being someone's manager, being a participant of a cycle. The list of
scopes, where grants come from, how the copy is refreshed, what happens when it is stale and the rules no
grant overrides are all in [scopes-and-grants.md](scopes-and-grants.md).

## What each role can do

| Role | Screens | Can do |
|---|---|---|
| Employee (anyone in the directory) | «Головна» [Home], «Вхід і участь» [Sign-in and participation], «Мої оцінювання» [My reviews], «Обрати колег для оцінки», «Мій звіт» [My report], «Як захищена анонімність» [How anonymity is protected], «Акаунт» [Account] | answer own forms; propose 3-6 peers (not in admin-picks mode); read and acknowledge own released report; check own receipt |
| Manager (directory `manager_email` of someone) | «Моя команда» [My team], plus the employee screens | approve, remove or add peers for direct reports (until the cycle is launched); see direct reports' released reports |
| Admin (`surveys_admin`) | «Цикли», «Прогрес», «Результати циклу» (publication tab only), «Відкриття результатів», «Система» [System] | create and set up cycles; launch and close; add people to a launched cycle; assign peers in admin-picks mode; open and cancel unlock windows; queue reminders and the "cycle closed" mail |
| HR (`surveys_hr`) | «Звіти 360°» [360 reports], «Прогрес», «Допомога учасникам», «Результати циклу», «Теплова карта й 9-box», «Відкриття результатів» (leak warnings only) | calibrate, recalibrate, publish; name the manager who gets report access; set potential in the 9-box; queue reminders; mark a form done or re-issue a lost ballot |
| Executive (`surveys_exec`) | «Теплова карта й 9-box» | read the department heatmap and the 9-box counts |
| Key holder (`surveys_key_holder`, never together with `surveys_admin`) | «Ключ тримача», «Код циклу», «Відкриття результатів» | create, verify and rotate a key file; report a leak; post the cycle code and record that it was posted; confirm a key share in an unlock window |

## What each role can see and cannot see

| Role | Sees | Never sees |
|---|---|---|
| Employee | own forms; own ballot state; own released report with comments; the published counts on the trust page | anyone's answers; who answered; another person's report |
| Manager | direct reports' released reports: figures always, comments only if the cycle's manager view is «Повний звіт» [Full report] and the access level allows it; pending peer nominations of direct reports | individual answers; who answered; reports of people they do not manage at release time; reports of people who have left |
| Admin | cycle setup; all peer lists; participation during the cycle as one coarse band («0%», «1-49%», «50-99%», «100%») and a coarse "not started" count («0», «1-4», «5+»); after close, per-person participation; the System screen | any answer; any report (the admin scope alone opens none); the 9-box and heatmap |
| HR | every released report (comments only if «HR бачить коментарі» [HR sees comments] is on and the access level allows); calibration table with names; the 9-box with names; per-person participation after close; reviewees with no valid answers («немає відповідей») | any individual answer; which answer came from whom; during the cycle, who has finished (the support screen never shows it) |
| Executive | department heatmap and 9-box **counts** only | names in the 9-box; a 9-box cell or a heatmap department with fewer than 3 people; individual reports |
| Key holder | own key state; which open cycles need which key file; leak warnings for own cycles; during an unlock window, which slots have confirmed | answers; reports (the holder scope opens none); other holders' key files |

## Who answered what

Nobody can see who answered what, in any role:

- The ballot is blind-signed, so the server cannot link it to the person who asked for it.
- The answer is encrypted in the browser and sent to the relay without the session cookie.
- After aggregation the raw answers are deleted.

Limits are listed in [anonymity.md](anonymity.md).

## Lists of non-respondents

- **During the cycle** (status launched), nobody sees per-person status. The progress screen shows only the
  coarse bands above. The support screen finds a person's rows only by their exact full e-mail address, logs
  every lookup, and its result never says whether the form was done.
- **After close**, «Прогрес» shows per person «Завершив» [Finished], «Закрито, частково» [Closed, partly] or
  «Закрито без відповіді» [Closed without an answer]. Admins and HR both see this. It is based on the "done"
  flag, which the form sets after sending. A person can also set it by hand with «Позначити виконаним» [Mark
  as done], and HR can set it from the support screen. So it is participation, not proof of an answer.
- After aggregation, HR's calibration table lists reviewees who got no valid answer as «немає відповідей» [no
  answers]. This is about the person being reviewed, not about who answered.

## Report access levels

Each cycle has an access level («Рівень доступу до звіту» [Report access level]), set in the draft and locked
at launch. It only narrows the two older settings (manager view, HR sees comments):

| Level (UI) | Effect on this branch |
|---|---|
| «Лише перегляд у порталі» [View in the portal only] (`view`) | manager and HR see figures but no comments, whatever the other settings say |
| «Перегляд і передавання» [View and share] (`share`, default) | the manager-view and HR-comments settings apply as set |
| «Перегляд, передавання й експорт» [View, share and export] (`full`) | as `share`, and those who may open the report, the reviewed person included, can also export it (CSV, print view, print button) |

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
