# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub: **Security → Report a vulnerability** on this
repository (a private security advisory). Do not open a public issue for a vulnerability.

Include what you found, how to reproduce it, and what an attacker gains. We aim to acknowledge a report
within 5 working days.

## Scope

In scope: the code in this repository (the `veilback` package: protocol core, migrations, jobs, web app,
vendored browser crypto bundle and its build manifest).

Out of scope: a particular deployment's infrastructure (reverse proxy, identity provider configuration,
database hosting, backups), and third-party dependencies (report those upstream).

## Known limitations (v0.1.2)

These are known and tracked for a later release:

1. **Key-holder keys are bound to an e-mail address.** The integrity code on a holder's public key is an HMAC
   over the e-mail address, and the holder rows (keys, leak records, revocation) are matched by address. A
   person whose address changes must have keys re-registered. Person identity (a stable key per person) is
   used for the directory, grants and the leaver check, not yet for holder keys.
2. **Participant and report-access overrides are matched by e-mail.** Participant rows and per-report access
   overrides carry an address, not a person key. An address that is reused by another person can match rows
   that belong to the previous holder of that address until HR removes them.
3. **No independent cryptographic review.** The protocol (blind-signature ballots, HPKE answers, Shamir-split
   result key) and its implementations have not been reviewed by an independent cryptographer. Treat this
   release as unaudited.
4. **The web and worker processes hold the full cycle secret for a moment.** During launch the web process
   holds the whole result key before it is split and wrapped to the holders, and during aggregation the job
   holds the rebuilt key in memory. Whoever controls those processes at those moments can read answers; run
   them on a host with limited administrator access and no debugger or core-dump collection.
5. **The participant's browser keeps local traces.** The receipt and its check data stay in the browser's local
   storage, and the browser's history and cache may show that the survey pages were opened. Anyone with access
   to that device or browser profile can see that this person took part (not what they answered). Use a private
   window on a shared device, or clear the site data after the survey.

Fixed and no longer limitations: the sign-in `state` is bound to the browser that started it (a pre-auth nonce
cookie checked in constant time), the launch-time check that a key holder is not an administrator of the same
cycle, and the exclusion of the ballot re-issue table from the emergency/backup path.

The anonymity model itself (blind-signature ballots, browser-side HPKE encryption, split result keys,
reporting thresholds) is not affected by these items.
