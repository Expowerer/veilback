# Veilback

Anonymous 360° reviews and pulse surveys where anonymity is enforced by cryptography, not by a setting an
admin can switch off.

- **Blind-signature ballots** (partially blind RSA after `draft-irtf-cfrg-partially-blind-rsa-02`, not yet an RFC): the server issues one ballot per reviewer without learning which
  ballot belongs to whom.
- **Encrypted answers** (HPKE, RFC 9180): answers are encrypted in the browser; only the key holders can open a
  cycle's results together.
- **Split keys** (Shamir 2-of-3): no single person, including the administrator, can open results alone.
- **Thresholds**: results show only when enough people answered.

Product lines: **Veilback 360** (360° review cycles) and pulse / eNPS waves (test and dev run modes). Real 360
cycles are off until the operator turns them on. There has been no independent security review.

Status: v0.1.20, early release. Extracted from a running deployment; this repository is the single source of
the core. Known limitations: [SECURITY.md](SECURITY.md).

## Documentation

How to run a cycle, per role (admin, HR, key holder, respondent, operator), and what the anonymity design does
and does not protect: [docs/README.md](docs/README.md).

## Quickstart (tests)

```
python -m venv .venv && . .venv/bin/activate
pip install build pytest httpx
python -m build --wheel && pip install dist/veilback-*.whl
python -m pytest tests -q
```

A deployment supplies its own adapters (directory, grants, notifier) via `SURVEYS_ADAPTERS_MODULE`; the
package defaults refuse to run until they are configured. Releases: [RELEASING.md](RELEASING.md).

## Licence

GNU Affero General Public License v3.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
