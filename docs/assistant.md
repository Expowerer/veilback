# A person's own assistant (MCP, read-only)

A person may connect their own AI assistant to the service and ask it about the 360 scores **that person already
sees**. It is read-only, it gives scores only, and it is **off by default**.

## Two switches

| Switch | Where | Default |
|---|---|---|
| `SURVEYS_ASSISTANT=1` | the deployment ([operator guide](operator-guide.md#settings)) | off: no route answers (404), no section on the account page, no box in the cycle setup |
| «Дозволити особистим асистентам читати оцінки цього циклу» [Let personal assistants read the scores of this cycle] | each 360 cycle, in its draft settings | off, also for every cycle made before this version and for a copy of a cycle. Frozen at launch |

A cycle is readable only when it has the box ticked, its [report access level](roles.md#report-access-levels) is
«Перегляд, передавання й експорт» [View, share and export] (`full`: the level that forbids download forbids the
assistant too), and its reports are published. A report HR or a manager already reads before the person has it (the check
step, [hr-guide.md](hr-guide.md#checking-and-opening-reports)) is not given out here.

## Connecting

1. «Акаунт» [Account] → «Асистент» [Assistant]: give a name and a number of days (1-90, 30 suggested), press
   «Підключити асистента» [Connect an assistant].
2. The secret is shown **once**. Only its SHA-256 hash is stored.
3. In the assistant, add a remote MCP server: the address `<base URL>/app/assistant`, transport HTTP, with the header
   `Authorization: Bearer <secret>`.

At most 3 active connections per person. The list shows each one's expiry and last use.

**Warning, also on the account page:** what is asked, together with the scores in the answer, goes to the outside
service the person uses. This service cannot control what happens there.

## Tools

| Tool | Arguments | Who | Gives |
|---|---|---|---|
| `my_reports` | | anyone | cycle and publication date of the person's own reports |
| `my_report` | cycle | the reviewed person | that report's scores |
| `team_reports` | | the manager named for access | cycle, person and date of direct reports' reports |
| `team_report` | cycle, person | the manager named for access | that report's scores |
| `cycle_reports` | cycle | `surveys_hr` | the people with a published report in the cycle |
| `report` | cycle, person | `surveys_hr` | that report's scores |
| `heatmap` | cycle | `surveys_hr`, `surveys_exec` | the department heat map (fully released cycle) |
| `cycle_summary` | cycle | `surveys_hr`, `surveys_exec` | the one-page summary of that heat map |

"Scores" of a report: the question texts, competency figures, per group the shown mean and its band, the group sizes of
the column headers, «not anonymous» for a lone manager, the average, the team average, the self-minus-others difference,
the total, the levels, weights and department median of a cycle that has them, the calibrated value, whether the person has left. A hidden group is returned as hidden, with the words the
screen uses. Groups are named by role only: with two managers the page also shows their names, the assistant does not.
The summary gives what the summary tab shows: departments and reports counted, strengths and growth areas with their
figures, and the differences between departments. Every answer says that it is scores only and, for one cycle, which
cycle and publication date.

A tool does not decide anything itself: a report is what the report page hands to its template, the heat map and summary
are what the heat map screen hands to its template, the lists are the report list's query. Only the figures are copied out.

## Never returned

- any comment, open answer, open question or AI theme, and whether there are any or how many;
- the reason of a calibration;
- anything about a running cycle, including progress;
- reviewer names, who opened a report, receipts;
- any number for a hidden group, or how many answers a group below the threshold has;
- the comparison with an earlier cycle, development tips, the radar, the 9-box;
- reports shared by link with the person.

"No such person", "not yours", "not published" and "switched off for this cycle" are one and the same answer.

## Rights

Rights are read on every call; a connection stores none. A connection stops working at once when it is revoked or
expires, when its person leaves the directory or the account it was made with is unbound, and, on a dev deployment, when
the person loses their last grant. With stale grant or directory copies a person who holds a scope keeps only what a
signed-in session keeps: their own reports.

## Log

Every read of someone else's report is written to the log of report openings HR sees, with «Асистент» [Assistant] as the
screen, **before** the data is returned. If the line cannot be written, nothing is returned. As on the screens, a
person's own report is not logged, the lists and the heat map carry no names with scores and are not logged, and a repeat
within 10 minutes counts once. The secret and the figures are never written to the server log.

## Protocol and limits

`POST /app/assistant`, JSON-RPC 2.0 (MCP over HTTP): `initialize`, `tools/list`, `tools/call`, `ping`; notifications
are accepted with 202. No sessions and no server-sent events. Only the bearer secret is read: a browser cookie is never
accepted here. A request is at most 16 KB; a connection may make 60 calls a minute (counted per web process).

An archived cycle's reports are closed, here as on the screens: the lists leave it out and a call for it answers like
one for something that is not there. Restoring the cycle brings them back.

## Turning it off

- For everyone: remove `SURVEYS_ASSISTANT` and restart the web app. Connections stay in the database and work again if
  the setting returns before they expire.
- For one person: they revoke the connection on the account page. To end all connections:
  `UPDATE assistant_connection SET revoked_at = now() WHERE revoked_at IS NULL;` as the database owner.
- For one cycle: the box can only be changed while the cycle is a draft. After launch, the switch for everyone is the way.
