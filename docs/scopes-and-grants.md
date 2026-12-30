# Scopes and grants

A **scope** is a named right, such as `surveys_hr`. A **grant** gives one scope to one person. The engine does
not decide who holds a scope. The host application grants scopes, and the engine works from a copy. This page
explains the scopes, where the copy comes from, how it is refreshed, and the rules no grant can override.
For a role-by-role summary see [roles.md](roles.md).

## 1. The scopes

The engine knows eight scopes (`surveys_scores` and `surveys_security` are described below): `surveys_admin`, `surveys_pulse`,
`surveys_hr`, `surveys_exec`, `surveys_key_holder`, `surveys_ninebox`. The grants sync drops any other name, and the database accepts only names starting with
`surveys_`.

Employees and managers need no scope. Being in the directory copy is enough to sign in, answer forms,
nominate peers, read one's own report and see one's direct reports on «Моя команда» [My team].

Refusals:

- A browser page refused for a missing scope shows «Немає доступу» [No access], "У вас немає права відкрити
  цю сторінку." [You have no right to open this page.] (HTTP 403).
- Script requests get `{"detail": "not allowed"}`.
- A page or action that needs a scope is refused for everyone, with «Дані прав застаріли» [Access data is
  stale] (HTTP 503), while the copy is stale (section 3).

| Scope | Screen / action it unlocks | Without it |
|---|---|---|
| `surveys_admin` | «Цикли» [Cycles]: list, create, edit draft, participants, extra reviewer, close, completion notice | 403 |
| | launch page and launch | 403 |
| | «Прогрес» [Progress] and «Нагадати» [Remind] (also `surveys_hr`) | 403 |
| | «Відкриття результатів» [Opening results]: open / cancel a window | 403 |
| | «Результати циклу» [Cycle results]: the publication tab, read-only (also `surveys_hr`) | the tab is not shown |
| | «Обрати колег для оцінки»: every list; adds and approves peers for anyone; the only role that writes peers in admin-picks mode | sees own list and direct reports' lists only |
| | «Система» [System], and «Налаштування оцінювання» [Scoring settings] | 403 |
| `surveys_scores` (beside `surveys_admin`) | «Налаштування оцінювання»: change the score weights and levels | read only; saving is 403 |
| `surveys_scores` (beside `surveys_admin`), also | «Система» → «Правила анонімності»: turn a rule switch on or off | not shown; 403 |
| `surveys_security` (nobody has it by default; not beside `surveys_admin` or `surveys_hr`) | «Система» → «Правила анонімності»: confirm or refuse a switched-on rule for real cycles, never one the same person turned on | a real cycle with such a rule does not launch |
| `surveys_pulse` | «Пульс: конструктор» [Pulse: builder]: series, waves, launch and close; «Пульс: результати» (also `surveys_hr`); opening, changing and deleting the person's own pulse waves | 403; a 360 administrator does not see another person's pulse wave at all |
| `surveys_hr` | «Звіти 360°» [360 reports]: every published report | sees own and direct reports' reports only |
| | «Результати циклу»: calibration tab, calibrate, publish, name the manager for access | the calibration tab is 403; publish buttons say «лише HR (surveys_hr)» [HR only] |
| | «Допомога учасникам» [Participant support]: mark done, re-issue a ballot | 403 |
| | «Теплова карта й 9-box» [Heatmap and 9-box] with names; set potential | 403 (setting potential: 403) |
| | «Назви компетенцій» [Competency names]: match a renamed competency with its old name | 403 |
| | «Прогрес», «Нагадати» (also `surveys_admin`) | 403 |
| | «Відкриття результатів»: leak warnings | 403 |
| `surveys_exec` | «Теплова карта й 9-box»: counts only | 403 |
| `surveys_key_holder` | «Ключ тримача» [Key holder key]: create, verify, rotate, report a leak | 403 |
| | «Код циклу» [Cycle code]: own launched cycles, record that the code was posted | 403 |
| | being offered and accepted as a holder at a 360 launch | not listed |
| | «Відкриття результатів»: own cycles, confirm a key share | 403 |
| `surveys_ninebox` | nothing: only a placeholder route (`/app/screen/ninebox`) that returns a fixed JSON stub. The 9-box is opened by `surveys_hr` and `surveys_exec` | - |

The UI names the scopes as follows:

- «Акаунт» [Account]: «Безпека правил» (`surveys_security`), «HR-адмін» (`surveys_admin`), «Пульс-адмін» (`surveys_pulse`), «Звіти HR» (`surveys_hr`), «Тримач ключа»
  (`surveys_key_holder`), «Керівництво (CEO)» (`surveys_exec`).
- Test sign-in and view-as: «Адмін циклів», «Пульс-адмін», «HR», «Керівництво», «Тримач ключа», «9-box».

The 360 and the pulse rights are apart (migration 0285): `surveys_admin` opens nothing of the pulse
administration and `surveys_pulse` nothing of the 360 administration. Who held `surveys_admin` when an existing
database was upgraded keeps both, for as long as they hold `surveys_admin`; to end the pulse right of such a
person earlier, delete their row from `pulse_admin_carried`. Neither right goes together with a key holder's seat.

## 2. Where grants come from

The host application owns the grants. The engine asks the host for two things, through the adapter module
named by `SURVEYS_ADAPTERS_MODULE` ([operator-guide.md](operator-guide.md#parts)):

| Adapter function | Returns | The engine expects |
|---|---|---|
| `grants_provider()` | an object whose `open()` is a context manager yielding a grants source | the source's `rows()` returns a list of `{"email": <work e-mail>, "scope": <scope name>}`; only `surveys_*` rows matter. The provider should connect with a minimal, read-only role and refuse otherwise |
| `directory_source()` | an object with `fetch()` | a list of raw people records, one per person record in the HR system: employment status, work e-mail, display name, the manager's work e-mail, department, and an immutable record id. The exact field names are the ones read by `veilback.core.directory` |

The engine never writes to the host. It reads the two sources, cleans them and stores its own copy in the
surveys database:

- Directory: a person is copied only if their status is active or part-time, they have a valid work e-mail
  (and one of the allowed domains, if `SURVEYS_DIRECTORY_EMAIL_DOMAINS` is set) and they do not look like a
  test profile.
- Each person gets a stable **person key**, derived from the record id. It survives an address change.
- A grant is stored with the address and the person key of whoever held that address when it was first
  copied. A grant counts only for that person.

## 3. How the copy is refreshed

One job, `python -m veilback.jobs.directory_sync`, connected as `surveys_sync`:

| Flag | Copies | Suggested schedule |
|---|---|---|
| `--directory` | the active people, and a list of addresses that cannot be given to one person | hourly |
| `--grants` | the `surveys_*` grants | every 5 minutes or less |
| (none) | both | - |

Each copy is replaced in one transaction, so the app never sees half a copy. A successful run records its
time. A failed run leaves the old copy and the old time in place.

**Maximum age.** `SURVEYS_SYNC_MAX_AGE_SECONDS` (default 86400, one day) is the oldest a copy may be. If
either copy is older, or was never synced, every page and action that needs a scope answers 503 «Дані прав
доступу застаріли або ще не синхронізовані (…); привілейовані дії тимчасово недоступні.» [Access data is
stale or not yet synced; privileged actions are temporarily unavailable.]

These keep working: the home page, forms and ballots, nominations, «Моя команда», the trust page and the
account page. Test mode has no sync job and skips this check.

**The System screen** (`surveys_admin`) has two rows, «Копія довідника» [Directory copy] and «Копія прав
доступу» [Grants copy]. Each shows the age of the last successful sync, or «ще не синхронізовано» [not yet
synced]. It shows «потребує уваги» [needs attention] and «копія застаріла» [copy is stale] past the maximum
age.

**What the sync will not copy:**

- scopes the engine does not know;
- a grant whose address now belongs to a different person than the one it was first copied for. The grant
  keeps the old person, matches nobody, and is counted as "withheld" in the job's output until the host
  drops and re-issues it;
- `surveys_admin` for anyone who is a key holder (matched by address or by person) of a cycle that is launched or
  closed and not yet aggregated. The row is skipped and remembered. It is copied by the first sync after that cycle is
  aggregated;
- a directory result with nobody in it: the run is refused and the old copy stays;
- people whose address is shared by several active records, or whose record has no id. They get no
  directory row, and so no rights.

## 4. Granting and revoking in practice (engine side)

After the host has added or removed a grant:

1. Wait for the next `--grants` run, or run `python -m veilback.jobs.directory_sync --grants` yourself.
2. The change applies at once after that run. The app re-reads the copy on every request, so nobody needs to
   sign in again.
3. Check «Система»: «Копія прав доступу» should show a fresh time. The person can check «Акаунт», which lists
   their own scopes.

| Change | Takes effect |
|---|---|
| scope removed in the host | at the next grants sync: the person's next request is refused. Before that sync the copy still grants it |
| scope added in the host | at the next grants sync |
| person removed from the directory (left) | at the next directory sync. Their session ends on the next request, they cannot sign in, and their grants match nobody |
| person's address changed in the HR system | at the next directory sync. Sign-in follows the account; grants follow the person key. Holder keys and participant rows are still matched by address (see section 5) |

**When a scope is lost mid-cycle:**

- **Cycle admin**: cycles have no per-admin owner. Any other `surveys_admin` can continue (close, open the
  unlock window). If nobody else holds the scope, the cycle just waits.
- **Key holder** loses `surveys_key_holder`: they can no longer open the holder pages, so they cannot confirm
  in an unlock window. Their part of the key stays. The other two holders can still open the results, and
  restoring the scope restores access. Losing the scope does not count as "gone": only leaving the directory
  does (two holders gone abandons a test cycle; a real one waits for the operator; see [key-holder-guide.md](key-holder-guide.md#if-a-holder-leaves)).
- **Key holder gains `surveys_admin`** while one of their cycles is open: the sync does not copy that admin
  grant until the cycle is aggregated.
- **HR**: calibration and publication wait for someone with `surveys_hr`. Published reports are unaffected.
- **Manager** (a directory relation, not a scope): report access is fixed at publication. A later manager
  change in the directory does not move access to an already published report.

## 5. Rules no grant overrides

- **Holder is never admin.** A `surveys_admin` cannot register a holder key, is not offered as a holder, is
  refused at launch (by the app and by a database trigger) and cannot confirm in an unlock window. The sync
  holds back a new admin grant for an open cycle's holder.
- **Run mode.** In real mode, launch needs `SURVEYS_REAL_CYCLES=1`, and close, the unlock window, calibration,
  publication and receipts work only on cycles launched as real, whatever scopes a person holds. View-as, test
  sign-in, demo data, fake fill and 2-of-2 holders exist only in test or dev mode ([operator-guide.md](operator-guide.md#run-modes)).
- **Test-cycle gates.** In test mode those steps work only for cycles named `TEST…`; in dev mode for every
  cycle. Neither mode acts on a real cycle.
- **View-as cannot write.** While viewing as someone, every state-changing request is refused («Лише для
  читання» [Read only]), except starting, switching and stopping the view and signing out; only test cycles are
  visible. The viewer's own current scopes are re-checked on every request.
- **Act-as writes, on test data only.** «Діяти як…» [Act as] needs its own setting and its own list of admins, test or
  dev mode, and a database where no cycle was ever launched as real. Key-holder actions, rights, sign-in, assistant
  connections and hand-sent mail stay refused ([test-mode.md](test-mode.md#test-as-act-as-another-person)).
- **Dev sign-in.** In dev mode only people holding at least one `surveys_*` grant can sign in.
- **No scope opens answers.** No scope reads an individual answer. The admin scope alone opens no report, with
  one exception in test and dev mode only: an admin on the view-as allowlist sees what the viewed person sees,
  reports included. Opening another person's report this way adds a line to the view log under the admin's own
  address. Executives never see 9-box names or groups below 3.
- **Address-matching limits** ([SECURITY.md](../SECURITY.md), items 1-2): holder keys and their leak and
  revocation records are matched by e-mail address. A changed address means re-registering the key.
  Participant rows and report-access overrides are also matched by address. A reused address can match the
  previous person's rows until HR removes them.

## 6. Checking who has what, inside the engine

| Where | Shows |
|---|---|
| «Акаунт» | the signed-in person's own scopes |
| «Система» | the age of the directory and grants copies |
| test sign-in page (test mode) | every directory person with their roles |
| view-as, act-as (test / dev, if enabled) | the app as another person sees it |
| launch page | the people with an active holder key and the key-holder right who are not admins |

There is no screen that lists all grants. Nor do any of these show:

- the grants the sync held back (the admin grant of an open cycle's holder);
- the "withheld" grants of reused addresses (only a count in the sync job's output);
- the list of addresses that got no directory row.

These are in the surveys database, readable by the operator.

## 7. Host application

The screen where grants are given and removed belongs to the host application, not to Veilback. Its
documentation describes who may grant which scope and how. Veilback only reads the result, through the
adapter in section 2.
