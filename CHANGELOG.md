# Changelog

## v0.1.1

Migrations 0045 to 0048 (run them in order; all additive).

- Unlock worker: a busy cycle-transition lock (lock_not_available / 55P03) no longer refuses the window or ends the worker; the pass rolls back, leaves the window and shares untouched and retries on the next poll.
- Access revocation: the directory and grant copies record when they last synced successfully (`sync_status`).
  A copy older than `SURVEYS_SYNC_MAX_AGE_SECONDS` (default one day) stops granting access. View-as exists only
  with `SURVEYS_ALLOW_IMPERSONATION=1`.
- One run mode: `SURVEYS_RUN_MODE` = `real` | `test` | `dev` (unset = real). `SURVEYS_TEST_MODE=1` and
  `SURVEYS_DEV_TEST_LAUNCH=1` still work as aliases; contradictory settings refuse to start. The aggregation and
  unlock jobs read the same mode.
- Stable identity: people are keyed by a person key kept in `person_source`, so a changed or reused e-mail
  address no longer hands one person's grants or sign-in marker to another. Addresses that cannot be given to
  one person are listed on the mismatch list.
- State integrity: every connection checks `SURVEYS_EXPECTED_DB` against `current_database()` and refuses
  otherwise; every cycle status change takes one shared advisory lock (key 715360101), so a backup guard that
  holds the same lock serializes with launch, close, abandon, release and aggregation.
- Key holders: a holder proves possession of the private key when registering it (proof of possession).
- Retention: `python -m veilback.jobs.retention_purge` deletes released reports, receipts, audit rows,
  participation and re-issue records, and stale sign-in markers after configurable periods (daily is plenty;
  `--dry-run`, `--after-restore`). It runs as its own least-privilege role `surveys_retention` and reports raw
  answers that outlived aggregation (exit code 3) without deleting them.
- Free text is a per-cycle option (off by default, locked at launch). With it off the answer form shows no
  comment fields and aggregation rejects answers that carry comment text; the aggregation job now reads the
  setting.
- Receipt check wording no longer says an answer was "counted"; it says the answer was stored and was in the set
  the count read.
- Signing key size is `SURVEYS_SIGNER_KEY_BITS` (default 4096 in real mode, 2048 in test and dev). Pure-Python
  generation is slow: measured on a developer laptop, one 3072-bit key took 36 to 69 s and two 4096-bit keys took
  150 s and 380 s; a launch makes four keys (one per role). The launch screen generates them inside
  the request, so only test and dev launches use it; a real-mode deployment should set the size on purpose and
  allow for the launch time.
- Dependency: `cryptography` >= 47. Security notes refreshed (see SECURITY.md).

## v0.1.0 (2026-12-18)

First public release: protocol core, migrations, jobs, web app, vendored browser crypto bundle.
