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

## Known limitations (v0.1.0)

These are known, rated low, and tracked for a later release:

1. **Sign-in hardening.** The OIDC sign-in keeps the flow state server-side but does not bind `state` to the
   browser that started it (login CSRF class). Deploy behind a single trusted identity provider and keep
   sessions short until this is fixed.
2. **Separation of duties at launch.** The rule "a key holder is never an administrator of the same cycle" is
   documented but not yet re-checked at launch time. Operators should assign holders and administrators to
   different people.
3. **Backups and audit detail.** The emergency/backup path does not yet exclude the ballot re-issue table, and
   one audit detail field names the reviewer. Treat database dumps as sensitive and restrict who can read
   them.

The anonymity model itself (blind-signature ballots, browser-side HPKE encryption, split result keys,
reporting thresholds) is not affected by these items.
