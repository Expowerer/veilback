# Operator guide

For the person who installs, configures and runs Veilback. It names no hosting product. Compose files and
schedulers belong to your deployment. This guide lists what each process needs and how often it runs.

## Parts

| Part | How it runs | Database role |
|---|---|---|
| web app | `uvicorn veilback.web.web:app_factory --factory`, long-running, paths under `/app/` | `surveys_web` |
| relay (receives answers) | `python -m veilback.web.relay`, long-running, `POST /b/submit` | `surveys_submit` |
| directory + grants sync | `python -m veilback.jobs.directory_sync`, scheduled | `surveys_sync` |
| notification sender | `python -m veilback.jobs.notify_sender`, scheduled | `surveys_notify` |
| reshuffle, unlock worker, aggregation | `python -m veilback.jobs.aggregate_destroy` / `veilback.jobs.unlock_worker`, by hand per cycle | `surveys_aggregate` |
| abandon a real cycle whose holders are gone | `python -m veilback.jobs.lifecycle`, by hand, rare | `surveys_aggregate` |
| retention purge | `python -m veilback.jobs.retention_purge`, scheduled | `surveys_retention` |
| migrations | `python -m veilback.jobs.apply_migrations`, per upgrade | the database owner |

The relay must be reachable by browsers at `/b/submit` on the same site as the web app. The session cookie
is limited to `/app`, so it never reaches the relay. Both have a `/healthz` that returns `ok` without
touching the database.

A deployment supplies its own directory source, grants provider and notifier in a Python module named by
`SURVEYS_ADAPTERS_MODULE` (see `veilback.core.ports`). Without it, the jobs that need one stop with
"no … configured". The same module may supply branding and the protocol namespace.

Branding setting `trust_page` (default `True`): with `False` the page «Як захищена анонімність» (`/app/trust`)
answers 404 and no screen links to it, so people no longer see in the app what only that page shows (the counts
of the last closed cycle, the script hashes, how to verify the form, your `branding/trust_extra.html`). The
screens never print server commands: they say "the command from the operator guide", and the commands are here.

## Run modes

One variable, `SURVEYS_RUN_MODE` = `real` | `test` | `dev`. Unset means `real`. Every process reads it at
start; a cycle name or flag never changes it. The old aliases `SURVEYS_TEST_MODE=1` (test) and
`SURVEYS_DEV_TEST_LAUNCH=1` (dev) still work. An invalid value, or aliases that contradict each other or the
explicit value, stop the process from starting. The web log's first line states the mode.

| | real | test | dev |
|---|---|---|---|
| Purpose | the only mode for real answers | local demo with made-up data | dev database with real sign-in; all answers are test data |
| Sign-in | company identity provider | pick a user from a list, no identity provider | company identity provider; only people holding some `surveys_*` grant may sign in |
| Test cycle | none | name starts with `TEST` | every cycle |
| Launch | 360 cycles, only with `SURVEYS_REAL_CYCLES=1` | test cycles | every cycle |
| Ballots, close, unlock window, calibrate, publish, receipts | cycles launched as real | test cycles, never a real one | every cycle except a real one |
| Pulse launch | refused | test waves | every wave |
| 2-of-2 holders at launch | no | no | yes |
| Test-fill buttons (only with `SURVEYS_TEST_FILL=1`) | never | pulse waves with system-held keys | «Прогрес» of a 360 cycle and pulse waves with system-held keys |
| Demo data (heatmap with no cycle) | no | yes | no |
| View-as («Переглянути як…» [View as]) | never | with the allowlist + `SURVEYS_ALLOW_IMPERSONATION=1` | same |
| Act-as («Діяти як…» [Act as]): with writes | never | `SURVEYS_ACT_AS=1` + its own list of admins, and no cycle was ever launched as real in the database | same |
| Outside-AI paraphrase switch in the cycle builder | disabled | enabled | disabled; enabled with `SURVEYS_AI_PROVIDER=fake` or `openrouter` |
| Default signing key size | 2048 bits | 2048 | 2048 |
| Start-up checks | - | refuses if anything looks like prod: an env-name variable says prod, `SURVEYS_BASE_URL` is not localhost, `SURVEYS_ENTRA_CLIENT_SECRET` is set, or the database is not `surveys_dev` | refuses unless the database is `surveys_dev` and no env-name variable says prod |

Test mode adds a red banner «ТЕСТОВИЙ РЕЖИМ…» [TEST MODE] to every page. The env-name variables checked are
`SURVEYS_ENV`, `APP_ENV`, `ENVIRONMENT` and `DEPLOY_ENV`. The aggregation and unlock jobs apply the same dev
check to their own database URL.

## Settings

### Web app (`veilback/web/settings.py`)

| Variable | Default | Effect |
|---|---|---|
| `SURVEYS_WEB_DATABASE_URL` | required | the surveys database, as `surveys_web`; the app checks the role |
| `SURVEYS_SESSION_SECRET` | required | signs the session cookie and keys the opaque form links |
| `SURVEYS_BASE_URL` | required | public base URL; the sign-in callback is `<base>/app/auth/callback` |
| `SURVEYS_ENTRA_TENANT_ID` | required outside test mode | the tenant id, must be a GUID (no `common`/`organizations`) |
| `SURVEYS_ENTRA_CLIENT_ID`, `SURVEYS_ENTRA_CLIENT_SECRET` | required outside test mode | the app's own identity-provider registration |
| `SURVEYS_RUN_MODE` | `real` | see [Run modes](#run-modes) |
| `SURVEYS_VIEW_AS_ADMINS` | empty | comma-separated addresses allowed to use view-as; refused at start unless test/dev mode and `SURVEYS_ALLOW_IMPERSONATION=1` |
| `SURVEYS_ALLOW_IMPERSONATION` | off | `1` lets view-as exist (test/dev only) |
| `SURVEYS_ACT_AS` | off | `1` lets the admins of `SURVEYS_ACT_AS_ADMINS` act as another person, with writes ([test-mode.md](test-mode.md#test-as-act-as-another-person)); test and dev mode only. The web app refuses to start with it in real mode and on a database where a cycle was ever launched as real |
| `SURVEYS_ACT_AS_ADMINS` | empty | comma-separated addresses; each must also hold `surveys_admin`. Refused at start without `SURVEYS_ACT_AS=1` |
| `SURVEYS_ACT_AS_SECONDS` | 7200 | how long one acting lasts, 60 to 28800 |
| `SURVEYS_TEST_KEYS` | off | `1` offers [test keys](test-mode.md#test-keys-launch-and-unlock-without-key-holders) on TEST cycles: no anonymity; test/dev only, a real-mode process refuses to start |
| `SURVEYS_TRIAL` | off | `1` offers cycle administrators «Спробувати на собі», a [trial cycle](test-mode.md#trial-cycle-on-yourself) of made-up data, in any run mode. Needs `SURVEYS_MASTER_KEY` (the process refuses to start without it) and the unlock service. Off: no button, its addresses answer 404, the database starts no trial; an existing trial can still be removed. It switches on no test key and no test or dev mode |
| `SURVEYS_REAL_CYCLES` | off | `1` lets real mode launch real 360 cycles. Gates the launch only. The process refuses to start with it in test or dev mode, without `SURVEYS_MASTER_KEY`, or when the database URL names `surveys_dev` or no database. See [Real cycles](#real-cycles) |
| `SURVEYS_MANUAL_SCORES` | off | `1` lets HR change an overall score by hand (calibration), in test and dev mode only; any other value is off. [What it means](#changing-scores-by-hand) |
| `SURVEYS_TEST_FILL` | off | `1` shows the buttons that fill open forms with test answers ([test-mode.md](test-mode.md#a-full-run)); test and dev mode only. In real mode the web app refuses to start with it. Off: no buttons, their addresses answer 404 |
| `SURVEYS_SHARE_LINKS` | off | `1` lets a published report be passed to another person by link ([roles.md](roles.md#passing-a-report-to-another-person)). Off: no share section, sharing is refused, earlier links do not open. Set the same value for the web app and the notification sender |
| `SURVEYS_TEAM_REPORTS` | unset | The team report of a manager (team score, people by type of review and by topic, comparison of two cycles). Unset: cycles created from this version on. `1`: every cycle. `0`: off, the page is refused and nothing links to it |
| `SURVEYS_ASSISTANT` | off | `1` lets a person connect their own AI assistant to read, read-only, the scores they see ([assistant.md](assistant.md)). Off: no route answers, no account section, no cycle box. Each cycle must also allow it |
| `SURVEYS_SUPPORT_CONTACT` | empty | plain text: who to write to about a problem. Shown to everyone in the menu and on error pages; empty shows nothing. When it holds an e-mail address, the report page has «Повідомити про проблему», and the sender job mails that address |
| `SURVEYS_SUPPORT_RESPONSE` | empty | plain text: the promised response time, shown beside the contact (say there if it is shorter for critical errors during a cycle) |
| `SURVEYS_ANNOUNCE_PLACE` | empty | plain text: where the key holders post the cycle code, for example the name of an all-staff channel. Set the same value for the web app and the notification sender |
| `SURVEYS_SYSTEM_PEOPLE` | empty | comma-separated addresses of technical accounts; they are not offered as key holders and are refused at launch |
| `SURVEYS_PULSE_REAL_LAUNCH` | off | retired: `1` in real mode refuses to start ([pulse.md](pulse.md#limited-to-test-and-dev)) |
| `SURVEYS_SYNC_MAX_AGE_SECONDS` | 86400 | a directory or grants copy older than this (or never synced) refuses every privileged action; must be positive |
| `SURVEYS_MASTER_KEY` | unset | encrypts the cycle signing keys and stamps holder keys; unset means ballot issuance, launch and holder-key verification answer 503 |
| `SURVEYS_REPORT_KEY` | required in real mode | the private half of the [report key](#report-key). Web app only. Real mode refuses to start without it; a key that does not open the stored reports refuses the start too. Test/dev without it: the app starts, report pages answer 503 |
| `SURVEYS_SIGNER_KEY_BITS` | 2048 | signing key size, a multiple of 16 from 2048 to 8192. Launch makes four keys inside the request (see [Real cycles](#real-cycles)). Larger keys take far longer; 4096 bits has not been timed and is not advised |
| `SURVEYS_EXPECTED_DB` | required (may be unset only with `SURVEYS_TEST_MODE=1`) | every connection checks `current_database()` against it and refuses otherwise |
| `SURVEYS_ADAPTERS_MODULE` | the neutral defaults | host adapters, see above |

Fixed values: session cookie `surveys_session` on path `/app`, 8 hours; sign-in nonce cookie 10 minutes.

### Other processes

| Variable | Used by | Default | Effect |
|---|---|---|---|
| `SURVEYS_SUBMIT_DATABASE_URL` | relay | required | as `surveys_submit` |
| `SURVEYS_RELAY_HOST`, `SURVEYS_RELAY_PORT` | relay | `127.0.0.1`, `8091` | listen address |
| `SURVEYS_RELAY_URL` | web (dev fake fill only) | an internal default | where fake answers are posted |
| `SURVEYS_SYNC_DATABASE_URL` | directory sync | required | as `surveys_sync` |
| `SURVEYS_DIRECTORY_EMAIL_DOMAINS` | directory sync | empty | optional comma-separated allow-list of company mail domains |
| `SURVEYS_NOTIFY_DATABASE_URL` | notification sender | required unless mode is `off` | as `surveys_notify` |
| `SURVEYS_NOTIFY_MODE` | notification sender | `off` | `off` queues and sends nothing; other values come from your notifier. `live` is lowered to `allowlist` on any database not named `surveys` |
| `SURVEYS_NOTIFY_APP_URL` | notification sender | required unless `off` | the link in every mail |
| `SURVEYS_NOTIFY_WEBHOOK_URL`, `SURVEYS_NOTIFY_WEBHOOK_SECRET`, `SURVEYS_NOTIFY_ALLOWLIST` | notification sender | empty | passed to your notifier |
| `SURVEYS_ANNOUNCE_PLACE` | notification sender | empty | named in the launch mail of a real cycle |
| `SURVEYS_SHARE_LINKS` | notification sender | off | the web app's setting; off means no «your report was shared» mail |
| `SURVEYS_NOTIFY_TEAMS` | notification sender | off | `1` asks your notifier to send reminders in Teams too, see [Reminders in Teams](#reminders-in-teams) |
| `SURVEYS_AGGREGATE_DATABASE_URL` | reshuffle, unlock worker, aggregation, abandon | required | as `surveys_aggregate` |
| `SURVEYS_REPORT_PUBLIC_KEY` | unlock worker, unlock service, aggregation | required | the public half of the [report key](#report-key); without it, or when it does not belong to the key the web app last started with, nothing is aggregated or destroyed |
| `SURVEYS_ANTHROPIC_API_KEY`, `SURVEYS_OPENROUTER_API_KEY`, `SURVEYS_OPENROUTER_MODEL` | aggregation (only for cycles with AI paraphrase on) | empty | the outside AI; empty means no AI: a cycle with comment summaries is then not opened (nothing is destroyed) until a key is set |
| `SURVEYS_OPENROUTER_PROVIDERS` | same | `anthropic` | comma list of upstream providers, tried in this order; never any other |
| `SURVEYS_OPENROUTER_REASONING` | same | `off` | for a model that refuses to have reasoning switched off (HTTP 400): `low` asks for the least effort (cheaper), `default` sends no setting. No temperature is sent with either |
| `SURVEYS_OPENROUTER_ZDR` | same | on | `off` stops asking for zero data retention. No data collection and no fallback are always asked for |
| `SURVEYS_AI_QUESTIONS` | web | off | `1` shows «Запропонувати питання» in a draft cycle (real cycles too). Only the typed role name, up to 5 competency names and the language are sent, never people, answers, reports or the company's name. The web app needs the outside-AI key and routing settings above in its own environment. At most 20 requests a day for the deployment (days by Kyiv time). In real mode give the key to the web app only: the jobs that rewrite comments refuse an outside-AI key there. In dev mode, as for the paraphrase, no outside call without `SURVEYS_AI_PROVIDER=openrouter`; with `fake` the proposals are samples |
| `SURVEYS_AI_PARALLEL` | same | 16 | comments worked on at once, at most 64 |
| `SURVEYS_AI_MAX_CALLS`, `SURVEYS_AI_MAX_TOKENS` | same | 30000, 35000000 | hard cap per run, see [AI rewrite of a large cycle](#ai-rewrite-of-a-large-cycle) |
| `SURVEYS_AI_PROVIDER` | web, aggregation, unlock service | empty | test and dev only, refused in real mode. `openrouter`: use the OpenRouter key, also in dev mode, where a key is otherwise ignored. `fake`: sample paraphrases and themes with no outside call, wins over every key. Empty: in test mode chosen by the keys above, in dev mode no outside call |
| `DEPLOYED_IMAGE_SHA` | unlock worker, unlock service | `unknown` | the version string shown to holders on the unlock card; signed by the service |
| `SURVEYS_UNLOCK_REAL` | unlock service | off | `1` serves real windows; real mode with `SURVEYS_REAL_CYCLES=1` only. See [Real windows without an operator](#real-windows-without-an-operator) |
| `SURVEYS_UNLOCK_SIGNING_KEY` | unlock service | required with the above | path of the private signing key file |
| `SURVEYS_RETENTION_DATABASE_URL` | retention purge | required | as `surveys_retention` |
| `SURVEYS_RETENTION_*_DAYS` | retention purge | see [Retention purge](#retention-purge) | periods |
| `SURVEYS_OWNER_DATABASE_URL`, `SURVEYS_OWNER_ROLE` | migrations | required, the database owner | who may run DDL |

## Changing scores by hand

`SURVEYS_MANUAL_SCORES` is read at the start of the web process. In real mode the web app refuses to start with it
set to `1`, and a cycle launched as real never accepts a changed score, whatever the process. Off (the default): no
screen offers a change of a score and the save request is refused. Values stored earlier stay in use and stay marked
([hr-guide.md](hr-guide.md#calibration-off-by-default)).

Be clear with the people it concerns: **the switch belongs to whoever runs the server.** They can turn it on,
change scores through an HR account and turn it off again. Who can see what:

- HR can tell that it is on, because the controls appear. Nobody is notified, and switching it writes nothing to a
  cycle log. The web process writes one line at start (`manual score change: on` or `off`), visible only to who reads
  the server logs.
- A score that was actually changed is marked «Після калібрування» for everyone who can open the report, and the
  change is written to the cycle log with who made it.
- The switch limits the application. It is not a protection against a person who controls the server and its keys.

## Reminders in Teams

Off by default. The engine does not talk to Teams and holds no Teams secret: with `SURVEYS_NOTIFY_TEAMS=1` the
payload of the two reminders (before the deadline, and the one HR asks for) carries
`"channels": ["mail", "teams"]`. Recipient, subject, text and link are those of the mail. No other mail has the key.
A notifier or workflow that ignores it sends the mail only, so make it handle the key first:

- send the mail, then a personal (one-to-one) Teams message to `recipient_email` with `text`;
- the kind `problem_report` goes to the support address of `SURVEYS_SUPPORT_CONTACT`, not to a participant;
- answer success once the mail has left, even if the chat message failed: an error makes the sender try again, and
  the mail would go twice. The engine does not learn whether the Teams message arrived;
- the mode and allow-list of the mail cover the chat message too, as long as it goes out through the same `send`;
- send from a service or bot account that HR, administrators and managers cannot open. Its chats (and read marks),
  like a mail system's logs, show who was reminded, so who had not finished. Do not keep saved workflow executions.

A comment from real data reaches a report only as the AI rewrote it, never word for word. With AI rewrite off, or
when a comment gets no rewrite, the report has no such comment. A real cycle cannot launch with outside AI on, so
for now it cannot launch with free text or open questions either: nobody would read what people write. A real
cycle launched before this rule, with free text on, shows no comments, and its form says so. With AI on, all
comments are sent, the self review and a single
manager's comment included; a comment the AI marks as impossible to make safe is left out.

## AI rewrite of a large cycle

Comments go to an outside AI service that the operator chooses (the key, the model and the providers are settings).

Each comment takes 2 or 3 requests, rarely 4: one lists what could give the author away, one rewrites, and the
rewrite is asked for once more when the application's check refuses it. 16 comments are worked on at a time
(`SURVEYS_AI_PARALLEL`), in one random order. 150 people with 6 reviewers and 10 questions are up to 9,000 comments.

- **Cost.** With a small low-cost model, about 0.07 USD per 1,000 comments at list price (measured on made-up
  comments). It depends on the model you set: a larger model, the default included, costs many times more.
- **Before the first request** the job prints an estimate (the calls at 3 per comment, and
  `comments x about average tokens = total`) and stops, with nothing destroyed, when a cap cannot cover every comment.
  The message names the needed numbers.
- **A 429, a 5xx, a timeout or a broken answer** is retried 4 times (after 2, 5, 15 and 40 seconds). If the
  request still fails, on real data the whole run rolls back and the opening can be repeated (the holders send
  their shares again); test data keeps the remaining comments as written and the job says how many.
- **Duration.** 9,000 comments are about 18,000 to 27,000 requests; at 16 comments in parallel and 1.5 to 3 seconds
  per request that is about 30 to 80 minutes (an
  estimate, not a measurement; rate limits make it longer). The unlock window's 48 hours are checked before the
  run starts, not during it. The private key stays in the worker's memory for the whole run, and the run holds
  the cycle transition lock: launching, closing or publishing any cycle answers "busy" until it ends. Do not
  restart the worker meanwhile: the run would roll back.
- **Routing.** Requests ask for no data collection and zero data retention (see `SURVEYS_OPENROUTER_ZDR`), with no
  fallback to a provider you did not list. When OpenRouter has no such endpoint for the model at a listed provider, every request fails
  and nothing is destroyed. Its public list (`/api/v1/endpoints/zdr`, read 2026-12-23) showed the default model
  with zero data retention at `amazon-bedrock` and `google-vertex`, not at `anthropic`: try one run on test data
  first, and set `SURVEYS_OPENROUTER_PROVIDERS` if it fails.

## Real cycles

Off by default. Before you turn `SURVEYS_REAL_CYCLES=1` on, read [SECURITY.md](../SECURITY.md): there has been no
independent security review.

- **Proxy timeouts.** Launch creates four signing keys while the browser's request waits. At 2048 bits it took 50 to
  76 seconds on one PC. Every proxy in front of the web app needs a read timeout well above that. If a launch page
  ends in a timeout, reload it before pressing the button again.
- **The verification code.** The key holders post it ([key-holder-guide.md](key-holder-guide.md#the-cycle-code)).
  Agree on the place beforehand and set `SURVEYS_ANNOUNCE_PLACE`. The link has the form
  `<base>/app/reviews#c=<cycle id>&k=<code>`. Before the first real cycle, check that your mail or chat tool keeps
  the part after `#` when it rewrites links.
- **Turning the setting off** blocks new real launches only. Cycles already launched can still be answered, closed,
  opened and published.

## Report key

Finished 360 reports are encrypted in the database. One key pair per deployment does it; it is not the key the
holders use for answers, and nothing in the application ever creates it for you.

1. On a machine that is not the server, run `python -m veilback.jobs.report_key --new`. It prints both halves once.
2. Make **two offline copies** of `SURVEYS_REPORT_KEY` (the private half), kept by two named people in two places,
   for example printed or on an encrypted USB stick in a safe. Note who holds them and where.
3. Put `SURVEYS_REPORT_KEY` into the environment of the **web app only**, in the same secret store as
   `SURVEYS_MASTER_KEY`. Never into the database, the repository, an image, or anything that a database backup
   contains.
4. Put `SURVEYS_REPORT_PUBLIC_KEY` into the environment of the unlock worker, the unlock service and aggregation.
   It is not secret.
5. Start the web app before any aggregation: at start it records that it holds the key, and the job checks that
   record.
6. Check the copies: `python -m veilback.jobs.report_key --public` reads a private key from stdin and prints its
   public half, which must equal `SURVEYS_REPORT_PUBLIC_KEY`. Do it for each copy, offline.

**A lost key cannot be recovered.** The raw answers are destroyed at aggregation, so without the private half every
retained report is gone. **A leaked key** plus a copy of the database opens every report in that copy, also reports
purged later, until that copy expires. There is no rotation command yet: the app refuses to start with a key other
than the one the stored reports use.

## Database roles and why they are split

Migrations create six roles, all `NOLOGIN`. Giving each a login and password is a one-time step for you.

| Role | Can | Cannot |
|---|---|---|
| `surveys_web` | cycles, participants, issuance rows, reports, holder public keys, unlock windows | read answers (`submission`), spent tokens, or write a window's worker key |
| `surveys_submit` | insert answers, spent tokens and ballot slots (opaque hashes that let a changed answer be sent again); read the public keys of launched cycles | read participants, issuance, the directory or reports |
| `surveys_aggregate` | read and delete answers, write reports, run reshuffle and abandon | read issuance rows or the re-issue table (counts only, through functions) |
| `surveys_sync` | replace the directory and grants copies | everything else |
| `surveys_notify` | the mail outbox and the recipients it needs | answers, issuance, done flags |
| `surveys_retention` | delete expired rows | everything else |

The split keeps "who got a ballot" (web) and "what was answered" (submit and aggregate) in roles that never
see both. Every process checks its role at connect and refuses the wrong one. The web role is the only one
that ever holds a person's identity next to a ballot request.

## Applying migrations

1. Read the release's CHANGELOG entry for anything to do before or after. Each migration file runs in one
   transaction together with its `schema_migrations` row.
2. Run as the database owner:
   `SURVEYS_OWNER_DATABASE_URL=… SURVEYS_EXPECTED_DB=<name> python -m veilback.jobs.apply_migrations`
   - Files already applied are skipped.
   - It refuses when the login is not the owner, or when the database was set up with a different protocol
     namespace.
3. Upgrade the code (below), then restart web and relay.

Stop the scheduled jobs before step 2 and start them again after step 3. The web app and the jobs refuse to start
on a database that lacks one of their migrations; a newer database is accepted.

Going back to an earlier version is not supported: older code on an upgraded database shows again the reports
that HR or an administrator closed. To go back, restore the database backup made before the upgrade together with
the old code.

## Jobs and how often

| Job | Command | How often | Notes |
|---|---|---|---|
| directory sync | `directory_sync --directory` | hourly | replaces the directory copy with the active people; a person who left loses sign-in at the next run; an empty result is refused, the old copy stays |
| grants sync | `directory_sync --grants` | every 5 minutes or less | copies only `surveys_*` grants; a grant whose address now belongs to another person is withheld |
| relay close flush | built into the relay | every 15 s while the relay runs | writes a closed cycle's remaining answers and its close marker; the unlock window needs the marker |
| notification sender | `notify_sender` | every 5 minutes | derives due mails from cycle state and sends them; also refreshes HR's once-a-day warning about too few answers (also with mail off, if `SURVEYS_NOTIFY_DATABASE_URL` is set), so without this job there is no warning |
| reshuffle | `aggregate_destroy --cycle <id> --reshuffle` | once per cycle, after close and the close marker, before the unlock window | rewrites the cycle's answer rows in random order with new ids; then run `VACUUM FULL submission` to drop the old row versions |
| unlock worker | `unlock_worker --window <id>` | once per unlock window | see below |
| retention purge | `retention_purge` | daily | see below |
| stopped cycles | `lifecycle --cancellations` | every few minutes, only where neither the unlock service nor the unlock worker runs | destroys the answers of [stopped cycles](#a-real-cycle-stopped-by-two-people) |

No flag on `directory_sync` runs both syncs, each in its own transaction: when the grants cannot be read, the run fails but
the new directory stays, so a person who left has no access.

**What a stale copy means:** the web app trusts only its copies. If either copy has not synced successfully
within `SURVEYS_SYNC_MAX_AGE_SECONDS`, every privileged page and action answers 503 «Дані прав доступу
застаріли…» until a sync succeeds. This stops a revoked grant from living on because the sync is broken.
The employee's own flows keep working: forms, ballots, nominations, team, trust, account.

### Unlock worker and reshuffle

1. After an admin closes a cycle, wait until the relay has written the close marker (about 15 s).
2. Run `python -m veilback.jobs.aggregate_destroy --cycle <cycle id> --reshuffle`. It prints
   `{"reshuffled": N}`. Then run `VACUUM FULL submission`.
3. The admin opens the window on «Відкриття результатів». The card shows the command with the window id.
4. Run `DEPLOYED_IMAGE_SHA=<version> python -m veilback.jobs.unlock_worker --window <window id>`. Options:
   `--k` (group threshold, default 3), `--poll-seconds` (5), `--third-wait-seconds` (30).
5. At start, the worker abandons every closed cycle that can never be opened (two leak reports, or two holders
   gone on a cycle that is not real) and prints that. A real cycle with two holders gone is only reported and stays
   closed ([below](#a-real-cycle-whose-holders-are-gone)). The worker then prints the window fingerprint. Send it to the holders outside the app,
   with the version string.
6. The worker waits for shares. Exit codes:
   - 0: reports built and raw answers destroyed;
   - 3: refused (wrong shares or a failed run, nothing changed);
   - 5: window expired, cancelled or replaced;
   - 1: other error (type name only);
   - 2: database URL not set.

`aggregate_destroy --cycle <id> --k 3` with two shares on stdin is the same aggregation without the browser
ceremony. It needs the raw shares, which the holder pages never reveal. Exit codes: 3 conflicting answers
(possible tampering), 4 too many answers fail the schema (more than max(2, 5%)), 1 other.

### Unlock service

`python -m veilback.jobs.unlock_service` runs all the time as `surveys_aggregate` and replaces the two manual steps above
for test cycles. Every pass it reshuffles closed cycles and waves, serves open unlock windows with the same worker code,
closes cycles whose deadline has passed and carries out cancellations. In test and dev mode it runs on the database
`surveys_dev` only; in real mode it starts only with `SURVEYS_UNLOCK_REAL=1` ([below](#real-windows-without-an-operator)).

- Settings: `SURVEYS_AGGREGATE_DATABASE_URL`, `SURVEYS_RUN_MODE`, `SURVEYS_EXPECTED_DB`; optional
  `SURVEYS_UNLOCK_POLL_SECONDS` (3) and `SURVEYS_UNLOCK_HEARTBEAT` (a file path).
- Health check without a network port: `python -m veilback.jobs.unlock_service --healthcheck`.
- Give it the same AI settings and the same master key as a worker started by hand. It must run the same version as the web app.
- It writes once a minute whether it could make comment summaries (yes or no, never the key). While the answer is «no» and
  not older than 10 minutes, the web app refuses to launch a cycle that needs them. Without the service the web app does not
  know, and only the opening checks.
- A window served by the service is not a window an operator vouches for. For real cycles use the manual worker, or
  set the service up as below.

### Real windows without an operator

Off by default. **Not independently reviewed**; read the limits in [SECURITY.md](../SECURITY.md) first. The admin still
opens the window and 2 of 3 holders still confirm. The manual worker keeps working.

One-time set-up:

1. Apply migration 0102. PostgreSQL 17 or newer grants `surveys_aggregate` `MAINTAIN` on the answers table only, for
   `VACUUM FULL`. On an older server the service waits until the owner has run `unlock_service --vacuum <cycle id>`
   for each closed cycle.
   The service reads PostgreSQL's VACUUM report, so it switches the messages of its own session to English. The
   migration grants that right when a superuser applies it; otherwise a superuser runs
   `GRANT SET ON PARAMETER lc_messages TO surveys_aggregate;`. Without it, on a server whose messages are not English,
   the service marks nothing and publishes no window key (its log says so).
2. On the service's host, outside the web app's reach:
   `python -m veilback.jobs.unlock_service --make-key /secure/unlock-signing.pem`. It writes the private key (mode 0600,
   never overwrites) and prints the fingerprint. Mount the file into the service only; keep no other copy in the
   application, the repository or the database.
3. As the database owner (`SURVEYS_OWNER_DATABASE_URL`, `SURVEYS_EXPECTED_DB`):
   `python -m veilback.jobs.unlock_service --register /secure/unlock-signing.pem`.
4. Give each key holder the fingerprint yourself, outside the application (in person, a call, paper). They save it on
   «Ключ тримача».
5. Start the service with `SURVEYS_RUN_MODE=real`, `SURVEYS_REAL_CYCLES=1`, `SURVEYS_UNLOCK_REAL=1`,
   `SURVEYS_UNLOCK_SIGNING_KEY=/secure/unlock-signing.pem`, `SURVEYS_AGGREGATE_DATABASE_URL` (naming the real database),
   `SURVEYS_EXPECTED_DB`, `SURVEYS_REPORT_PUBLIC_KEY` and `DEPLOYED_IMAGE_SHA`. It refuses to start when a setting is
   missing or the key file is not the registered one.

What it does for real cycles: reshuffle after close and the close marker, `VACUUM` and `VACUUM FULL` of `submission`, then a
signed window key for each open window. A transaction open in the same database (a dump, the launch of another cycle)
delays the key until it ends. It serves no test cycle, closes and cancels nothing, and abandons only a cycle two people stopped: a cycle with two
leak reports or two holders gone is left alone (run the manual worker or `lifecycle --abandon` for it). The opening page
shows the admin an alarm when a run is refused, a window key is not signed by the service, or the service does not answer.
The key holders and the admin who opened a window get a mail (the notification sender must run).

- While a service key is registered, holders' browsers accept signed windows only: a window started by hand is refused,
  and there is no typed code. To start a window by hand, stop the service (it holds every window it serves) and delete
  the row in `unlock_service_key` (as the owner). To go back, `--register` the same key file again.
- A new signing key: stop the service, `--make-key` a new file, `--register` it, start, and give every holder the new
  fingerprint outside the application. Their browsers refuse the new key until they save it.
- Turning it off: stop the service. Delete the row in `unlock_service_key` (as the owner) to hide the holders' card and
  the alarms.

### A real cycle whose holders are gone

When two holders of a closed real cycle are not in the directory copy, the unlock worker prints the cycle id and
destroys nothing. Check the directory and its sync first: if the people come back, the cycle can be opened as
usual. To abandon it for good (the answers are destroyed unread):

`python -m veilback.jobs.lifecycle --abandon <cycle id> --operator <your work email>`

It needs `SURVEYS_AGGREGATE_DATABASE_URL` and `SURVEYS_EXPECTED_DB`. Exit codes: 0 done (prints the counts), 1
refused or failed, 2 database URL not set. It refuses any cycle that is not a real, closed one waiting for this
confirmation. The e-mail is stored in the audit journal as typed; only its shape is checked.

### A real cycle stopped by two people

HR of a cycle's list asks on «Зупинка опитування», with a reason, to stop a running real cycle; a different person
(another one of that list, or the holder of `surveys_security`) confirms, before the deadline. The cycle closes at
once and nothing of it can be opened. It cannot be undone. The answers are destroyed by the unlock service or, the next
time it starts, by the unlock worker; a deployment with neither schedules
`python -m veilback.jobs.lifecycle --cancellations` (`SURVEYS_AGGREGATE_DATABASE_URL`, `SURVEYS_EXPECTED_DB`), which
does nothing when there is nothing to destroy. No number of answers is published. The notification sender tells the
people who can confirm that a request waits, and after the stop the people who were invited.

No command abandons a cycle whose holders are still in the directory but have lost their key files. It stays
closed.

### Retention purge

`python -m veilback.jobs.retention_purge` (`--dry-run` for counts only). Needs `SURVEYS_EXPECTED_DB`.

| Class | Variable | Default days | Counted from |
|---|---|---|---|
| released reports (with versions, shown comments, overrides, 9-box potential, the cycle's data key with its last report, the 1-2-1 links and dates, the recommendations) | `SURVEYS_RETENTION_REPORT_DAYS` | 1825 | release; for a report never opened to its person, the closing of the cycle |
| receipt lists | `SURVEYS_RETENTION_RECEIPT_DAYS` | 90 | aggregation |
| audit journal, reminder records | `SURVEYS_RETENTION_AUDIT_DAYS` | 365 | row time |
| participation (assignments, issuance) | `SURVEYS_RETENTION_PARTICIPATION_DAYS` | 365 | aggregation |
| ballot re-issue records | `SURVEYS_RETENTION_REISSUE_DAYS` | 365 | aggregation |
| sign-in markers, saved interface language and own-group memberships of people gone from the directory | `SURVEYS_RETENTION_DIRECTORY_DAYS` | 365 | first run that found them gone |
| pulse result cells | `SURVEYS_RETENTION_PULSE_RESULTS_DAYS` | 1825 | aggregation |

Each class commits on its own. Last, it checks that no raw answers, spent tokens or key shares exist for an
aggregated cycle. If any do, it exits 3 without deleting them; this is a violation to investigate. Exit 2
means refused or failed.

**After restoring a backup**, run it with `--after-restore` before reopening web, relay or any job.

## The System screen

«Система» [System], `/app/system`, for `surveys_admin`. Tiles count cycles (total, active, finished, draft).
Each row shows «працює» [working] or «потребує уваги» [needs attention]:

| Row | Needs attention when |
|---|---|
| «Реальні цикли» [Real cycles] | never; it shows «увімкнено» [on] or «вимкнено» [off] |
| «База даних» [Database] | never; it shows the response time of `SELECT 1` (if the database is down the page does not load) |
| «Версія пакета» [Package version] | never; it shows the installed `veilback` version |
| «Черга сповіщень» [Notification queue] | at least one mail is in status `failed` (gave up after 5 tries, or a reminder past its day) |
| «Копія довідника» [Directory copy] | never synced, or older than `SURVEYS_SYNC_MAX_AGE_SECONDS` («копія застаріла» [copy is stale]) |
| «Копія прав доступу» [Grants copy] | same, for grants |

## Sign-in failures

A failed sign-in writes one warning line on the `surveys.web` logger: `sign-in failed: reason=<class>`. It
never includes the address, token or any claim. The person sees «Sign-in failed.» or a specific message.

| Reason | Meaning |
|---|---|
| `unknown_state` | the sign-in state is unknown or older than 10 minutes |
| `wrong_browser` | the callback came to a browser that did not start the sign-in |
| `idp_error` | the identity provider returned an error |
| `wrong_tenant` | the token is from another tenant |
| `no_email_claim` | the token has no e-mail |
| `email_mismatch` | e-mail and preferred username differ |
| `guest_account` | a guest account; only members are allowed |
| `no_account_id` | no `oid`/`sub` in the token |
| `not_in_directory` | the person is not in the directory copy («Your account is not in the directory.») |
| `no_grant_dev` | dev mode: the person holds no `surveys_*` grant |
| `not_test_user` | test mode: the picked address is not in the directory |

## Running the test suite

From a checkout:

```
PYTHONPATH=src python -m pytest -q tests
```

- Tests that need Node.js are skipped when `node` is not installed.
- Database tests need a scratch PostgreSQL server you can throw away. Set `VEILBACK_TEST_PG_ADMIN_URL` (most
  database modules) and `VEILBACK_TEST_PG_DSN` (the post-release module) to a superuser DSN of that server.
  Each module creates a fresh database, applies every migration and drops it afterwards.
- Without these variables the database modules are skipped.
- Without the database tier the suite takes about a minute; one measured run took 52 s on a developer laptop
  (581 passed, 44 skipped).
- Never point the variables at a server that holds real data.

## Guest mails

Mails to outside reviewers go through the same outbox and sender as every other mail: with the sender `off`, a guest gets no
code and cannot sign in with one. The notifier receives both the link and the code, so do not let a mail workflow save its
executions for these mails. The link's token is after `#` and never reaches a server or proxy log.

## Upgrading

### To 0.1.23

1. Back up the database and stop the scheduled jobs, the notification sender first: the old sender calls a database
   function that migration 0321 drops.
2. Look at the drafts of real cycles: a draft with two key holders from HR is now refused at launch.
3. Apply the migrations, install the wheel, restart web and relay, then start the jobs.
4. Set `SURVEYS_SUPPORT_CONTACT` to a mail address, or reports have no «Повідомити про проблему» button.

Going back to an earlier version is not supported: older code on an upgraded database shows again the reports
that HR or an administrator closed. To go back, restore the database backup made before the upgrade together with
the old code.

### To the next version

`0140_reminder_plan.sql`, `0141_self_must_choose.sql`, `0142_delete_finished_cycle.sql` only add and delete nothing. Apply
them, install the wheel, restart the web app and the notification sender. Existing cycles keep their reminders and their
forms. Your notifier may get one new `kind`, `reminder_admin` (the administrators' letter), and a reminder's `cycle_name`
may name several cycles.

`0106_assistant.sql` only adds (a cycle column, off, and a table for personal connections): apply it, install the wheel,
restart the web app. Nothing changes until `SURVEYS_ASSISTANT=1` is set and a new cycle allows it
([assistant.md](assistant.md)).

`0095_report_encryption.sql` and `0096_report_view_audit.sql`. **0095 deletes every existing report** (test reports:
they cannot be encrypted by SQL). It refuses to run when a report of a real cycle exists. Steps, in this order:

1. Make the [report key](#report-key), with its two offline copies, and set both variables.
2. Stop the web app and the jobs. Apply the migrations.
3. As the database owner run `VACUUM FULL report, report_version, report_potential`, so that the deleted plain rows
   leave the data files. Backups made before this step still hold them: let them expire or delete them.
4. Install the wheel and start the web app first, then the jobs.
5. Check: `SELECT left(payload::text, 40) FROM report LIMIT 3` (after the first new cycle) shows only `{"v": 1, ...`.
6. Keep a note of a test restore: a database backup restored without the key shows no report text.

`0087_people_after_launch.sql`: apply it, install the wheel, restart the web app and the notification sender. It
adds the one function that may add reviewers to a launched cycle, and lets the sender read `participant.done`, so
that reminders skip people who have finished. Run the new aggregation job afterwards: an older one does not raise
the group thresholds for added reviewers.

### To 0.1.13

`0085_reviewer_list_frozen.sql`: apply it, install the wheel and restart the web app. The list of reviewers of a
launched cycle is now fixed, in the database too. A proposal that was still pending in a running cycle can no
longer be approved, so look at the running cycles before you upgrade. A hand-made or restored `participant` row
for a cycle that is not a draft is refused as well.

### To 0.1.12

`0084_report_audit_ref.sql`: apply it before the new app starts. From 0084 the audit row of a report export reads
`report 360 csv; report <id>`, where the id is `report.audit_ref`. To see whose report it was:
`SELECT reviewee FROM report WHERE audit_ref = '<id>'` (needs read access to `report`; after retention has removed
the report the id resolves to nothing).

### To 0.1.11

Install the new wheel and restart the web app. No migration.

### To 0.1.10

Two migrations, `0082_person_language.sql` and `0083_peer_choice_open.sql`: apply them before the new app (and the notification sender) starts. 0082 adds the
saved interface language per person (person key and `uk` or `en`, no time). A signed-in person's choice of UA/EN is kept
with their account, and mails to them are sent in it; without a saved choice they are Ukrainian. Mails to outside
reviewers carry both languages. 0083 hides a draft from everybody but admins until one of them opens peer choice
(a draft where people have already proposed peers for themselves stays open). Then install the wheel and restart web, relay and jobs.

### To 0.1.9

Install the new wheel and restart the web app. No migration.

### To 0.1.8

Install the new wheel and restart the web app. No migration. Do not restart the web app while a launch is running: the launch
is rolled back, the cycle stays a draft and must be launched again.

### To 0.1.7

Install the new wheel and restart the web app. No migration.

A proxy in front of the web app must allow a burst of about 60 requests per visitor address: the first visit to an answer
form loads about 40 small files. An office behind one address needs more.

### To 0.1.6

1. Back up the database.
2. Install the new wheel, then apply the migrations after 0067 before the new web app and jobs serve anything.
3. Restart web, relay and the scheduled jobs. The unlock worker must run the same version as the web app.
4. Optional, test and dev only: run the [unlock service](#unlock-service-test-and-dev), and set `SURVEYS_AI_PROVIDER=fake`
   to show AI themes without an outside call.
5. For pulse results by location or length of service, the directory source must supply `LocationName` (or `Location`)
   and `Dateofjoining`. Only the band of the length of service is stored, never the date.
   For the job title on «Співробітники» [Employees] it must supply `Designation`.

### To 0.1.5

1. Back up the database.
2. Install the new wheel, then apply migrations 0064 to 0067 before the new web app and jobs serve anything.
3. Restart web, relay and the scheduled jobs. The unlock worker must run the same version as the web app.
4. Optional, test and dev only: `SURVEYS_PULSE_SEGMENTS=1` gives waves launched from then on results by department.

### To 0.1.4

1. Back up the database.
2. If your database does not have migration 0052 yet, check for duplicate released reports. 0052 adds a unique
   constraint and fails on them:
   `SELECT cycle_id, reviewee_person, count(*) FROM report WHERE reviewee_person IS NOT NULL GROUP BY 1, 2 HAVING count(*) > 1;`
   It must return no row.
3. Remove `SURVEYS_PULSE_REAL_LAUNCH` from real-mode processes; they refuse to start with `1`.
4. Install the new wheel, then apply the migrations (0049 to 0063) before the new web app and jobs serve anything.
   The new code reads columns that the migrations add.
5. Restart web, relay and the scheduled jobs.

Cycles launched before this upgrade are not marked as real. Real mode refuses every later step on them.

## Upgrading by a pinned wheel

1. Take the release's wheel and its published sha256 ([RELEASING.md](../RELEASING.md)). Nothing updates on
   its own.
2. Check the hash: `sha256sum veilback-X.Y.Z-py3-none-any.whl` must equal the published value.
3. Install that exact file in every image or environment that runs a part listed above.
4. Apply migrations (see above), then restart web, relay and the scheduled jobs.
5. Open «Система» and check that «Версія пакета» shows the new version.
6. Record the tag, commit, sha256 and build command next to the vendored wheel.
