# Roles and rights

Rights come from two places:

- **Scopes** are grants copied from the host application's grants store by the grants sync job. The app knows
  five: `surveys_admin`, `surveys_hr`, `surveys_exec`, `surveys_key_holder` and `surveys_ninebox`. The app
  re-reads them on every request, so a removed grant takes effect at the next sync.
- **Relations** need no scope: being in the directory (employee), being someone's manager, being a participant
  of a cycle.

`surveys_ninebox` is synced and listed, but no screen on this branch checks it. The 9-box is opened by
`surveys_hr` and `surveys_exec`.

If the directory copy or the grants copy is older than the configured maximum age (default one day) or was
never synced, every action that needs a scope is refused with «Дані прав доступу застаріли…» [Access data is
stale]. The employee's own pages keep working: forms, ballots, nominations, team, trust page, account.

## What each role can do

| Role | Screens | Can do |
|---|---|---|
| Employee (anyone in the directory) | «Головна» [Home], «Вхід і участь» [Sign-in and participation], «Мої оцінювання» [My reviews], «Обрати колег для оцінки», «Мій звіт» [My report], «Як захищена анонімність» [How anonymity is protected], «Акаунт» [Account] | answer own forms; propose 3-6 peers (not in admin-picks mode); read and acknowledge own released report; check own receipt (test cycles only) |
| Manager (directory `manager_email` of someone) | «Моя команда» [My team], plus the employee screens | approve, remove or add peers for direct reports; see direct reports' released reports |
| Admin (`surveys_admin`) | «Цикли», «Прогрес», «Результати циклу» (publication tab only), «Відкриття результатів», «Система» [System] | create and set up cycles; launch and close (test cycles); assign peers in admin-picks mode; open and cancel unlock windows; queue reminders and the "cycle closed" mail |
| HR (`surveys_hr`) | «Звіти 360°» [360 reports], «Прогрес», «Допомога учасникам», «Результати циклу», «Теплова карта й 9-box», «Відкриття результатів» (leak warnings only) | calibrate, recalibrate, publish (test cycles); name the manager who gets report access; set potential in the 9-box; queue reminders; mark a form done or re-issue a lost ballot |
| Executive (`surveys_exec`) | «Теплова карта й 9-box» | read the department heatmap and the 9-box counts |
| Key holder (`surveys_key_holder`, never together with `surveys_admin`) | «Ключ тримача», «Відкриття результатів» | create, verify and rotate a key file; report a leak; confirm a key share in an unlock window |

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
| «Перегляд, передавання й експорт» [View, share and export] (`full`) | same as `share` |

The person's own report is never narrowed. No share or export function exists on this branch. `share` and
`full` differ only in name.
