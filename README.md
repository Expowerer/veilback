# Veilback

Anonymous 360° reviews and pulse surveys where anonymity is enforced by cryptography, not by a setting an
admin can switch off.

- **Blind-signature ballots** (RFC 9474): the server issues one ballot per reviewer without learning which
  ballot belongs to whom.
- **Encrypted answers** (HPKE, RFC 9180): answers are encrypted in the browser; only the key holders can open a
  cycle's results together.
- **Split keys** (Shamir 2-of-3): no single person, including the administrator, can open results alone.
- **Thresholds**: results show only when enough people answered.

Product line: **Veilback 360** (360° review cycles).

Status: private, pre-release. The code is being extracted from a running deployment; this repository becomes
the single source of the core.

## Licence

GNU Affero General Public License v3.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
