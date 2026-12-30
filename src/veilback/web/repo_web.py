"""SQL of the surveys web app. Runs as `surveys_web`, which has no privilege on the answer or ballot tables;
nothing here selects per-person answers (RULES R5). Every predicate is scoped by the signed-in email."""

from veilback.core.blind_ballot import key_role
from veilback.web import repo_team
from veilback.web.repo_report import own_published  # noqa: F401  (the home page line about an opened report)


def get_person(conn, email):
    """The directory copy row for this email (W3), or None."""
    return conn.execute(
        "SELECT work_email, display_name FROM directory WHERE lower(work_email) = lower(%s)", (email,)
    ).fetchone()


def sync_ages(conn) -> dict:
    """Seconds since the last successful sync of each copy ('directory', 'grants'); a never-synced type is absent."""
    rows = conn.execute(
        "SELECT sync_type, extract(epoch FROM now() - last_success_at)::float8 AS age FROM sync_status").fetchall()
    return {r["sync_type"]: r["age"] for r in rows}


def record_signin(conn, email):
    """W6: the first-sign-in marker (email only; surveys_web has INSERT only on it)."""
    conn.execute(
        "INSERT INTO directory_signin (work_email) VALUES (lower(%s)) ON CONFLICT DO NOTHING", (email,)
    )


def set_language(conn, email, lang):
    """The person's saved interface language (0082), by person key: it follows a rename."""
    conn.execute(
        "INSERT INTO person_language (person_key, lang) SELECT person_key, %s FROM directory "
        "WHERE lower(work_email) = lower(%s) AND person_key IS NOT NULL "
        "ON CONFLICT (person_key) DO UPDATE SET lang = excluded.lang", (lang, email))


def sign_in_language(conn, email, browser_lang):
    """The saved language, or None. With none saved, the browser's choice ('uk' / 'en') is saved first."""
    if browser_lang in ("uk", "en"):
        conn.execute(
            "INSERT INTO person_language (person_key, lang) SELECT person_key, %s FROM directory "
            "WHERE lower(work_email) = lower(%s) AND person_key IS NOT NULL ON CONFLICT DO NOTHING",
            (browser_lang, email))
    row = conn.execute(
        "SELECT l.lang FROM person_language l JOIN directory d ON d.person_key = l.person_key "
        "WHERE lower(d.work_email) = lower(%s)", (email,)).fetchone()
    return row["lang"] if row else None


def bind_identity(conn, tenant_id, account_id, email):
    """Sign-in: the directory row of the PERSON this account is bound to (binds it on first sign-in when the address
    matches exactly one person who has no account yet), or None. The address only picks the candidate; it never
    re-binds a person who already has another account."""
    return conn.execute(
        "SELECT work_email, display_name FROM bind_identity(%s, %s, %s)", (tenant_id, account_id, email)
    ).fetchone()


def identity_email(conn, tenant_id, account_id):
    """Every request: the CURRENT address of a bound account (follows a rename), or None (left / never bound)."""
    row = conn.execute("SELECT identity_email(%s, %s) AS e", (tenant_id, account_id)).fetchone()
    return row["e"] if row else None


def get_scopes(conn, email) -> set:
    """The `surveys_*` scopes of the person at this address, from the synced grant copy (W4). A grant counts only
    for the person it was issued to (`person_key`), never for whoever holds the address now."""
    rows = conn.execute(
        """SELECT g.scope FROM directory_grant g JOIN directory d ON d.person_key = g.person_key
            WHERE lower(d.work_email) = lower(%s)
           UNION SELECT 'surveys_pulse' FROM directory WHERE lower(work_email) = lower(%s) AND pulse_right(person_key)""",
        (email, email)
    ).fetchall()
    return {r["scope"] for r in rows}


def has_anyone(conn, email) -> bool:
    """The sidebar question about «Моя команда» (`repo_team.has_anyone`)."""
    return repo_team.has_anyone(conn, email)


def may_compare(conn, email) -> bool:
    """The sidebar question about the pilot comparison (0334): a named reader of some cycle's originals, today."""
    return conn.execute("SELECT 1 FROM comparison_cycles(%s) WHERE may_read LIMIT 1", (email,)).fetchone() is not None


def may_stop(conn, email) -> bool:
    """The sidebar question about stopping a real cycle (0350)."""
    return conn.execute("SELECT 1 FROM cycle_stop_list(%s) LIMIT 1", (email,)).fetchone() is not None


def list_my_cycles(conn, email):
    """Launched cycles this person takes part in, as reviewer or reviewee (W3). Names only."""
    return conn.execute(
        """SELECT DISTINCT c.id, c.name, c.test_keys, c.closes_at, c.owner_rules
             FROM participant p JOIN cycle c ON c.id = p.cycle_id
            WHERE c.status = 'launched'
              AND ((lower(p.reviewer) = lower(%s) AND p.approved) OR lower(p.reviewee) = lower(%s))
            ORDER BY c.name""",  # a peer who is only proposed (0150) is not told yet
        (email, email),
    ).fetchall()


def list_my_waves(conn, email):
    """Open pulse waves of this person whose ballot was not taken yet: what the home page still asks for."""
    from veilback.web import repo_pulse  # local, like generate_role_keys: keeps this module light to import
    waves = [w for w in repo_pulse.my_waves(conn, email) if not w["issued"]]
    if not waves:
        return waves
    again = {r["cycle_id"] for r in conn.execute("SELECT cycle_id FROM pulse_reopened_waves(%s)", (email,)).fetchall()}
    return [{**w, "reopened": w["cycle_id"] in again} for w in waves]


def list_peer_choices(conn, email):
    """The cycles whose peer choice waits for this person, for the home page: picks to decide, a list the manager
    fills in, or an own list that is not confirmed or has fewer than 3 names. While the choice is open: in a draft (0083), or after the
    launch for a list that still waits (0150). Never a draft an admin still prepares."""
    from veilback.web import repo_nominate  # local, like repo_pulse above
    out = []
    for c in repo_nominate.open_cycles(conn, email):
        draft, mode = c["status"] == "draft", c["reviewer_mode"]
        if c.get("late_mine"):  # 0260: a colleague asked for after the launch waits for this person
            out.append({**c, "adds": False})
            continue
        if mode == "admin" or not c["peers_open"]:  # after the launch too: a waiting list there is the admin's (0150)
            continue
        adds = mode == "manager" and c["leads"] if draft else mode != "approver" and c["led_wait"]
        own = mode != "manager" and c["takes_part"] and (draft or c["own_waits"])
        if c["to_decide"] or adds or (own and (c["own_unconfirmed"] or c["own_peers"] < 3)):
            out.append({**c, "adds": adds})
    return out


def list_my_tasks(conn, email):
    """The reviewer rows of this person only (never what others review or who reviews them)."""
    return conn.execute(
        """SELECT c.id AS cycle_id, p.reviewee, p.role, p.done, p.declined,
                  form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role) AS cancelled,
                  COALESCE(d.display_name, p.reviewee) AS reviewee_name,
                  EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = p.cycle_id AND lower(i.reviewer) = lower(p.reviewer)
                           AND lower(i.reviewee) = lower(p.reviewee) AND i.role = p.role) AS issued,
                  EXISTS (SELECT 1 FROM ballot_reissue b WHERE (b.cycle_id, b.reviewer, b.reviewee, b.role)
                           = (p.cycle_id, p.reviewer, p.reviewee, p.role)) AS reopened
             FROM participant p JOIN cycle c ON c.id = p.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
            WHERE c.status = 'launched' AND p.approved AND lower(p.reviewer) = lower(%s)
            ORDER BY c.name, p.reviewee, p.role""",
        (email,),
    ).fetchall()


def generate_role_keys(master_key, bits) -> dict:
    """B4: one RSA key per role, private half encrypted under the master key. The four are made at the same time (seconds
    with OpenSSL, a minute or more without it) and without a connection on purpose: the caller must hold no transaction
    and no lock meanwhile."""
    from concurrent.futures import ThreadPoolExecutor
    from veilback.core import role_keys  # local: keeps the web query module light to import
    with ThreadPoolExecutor(len(role_keys.ROLES)) as pool:
        keys = pool.map(lambda _: role_keys.generate_role_key(master_key, bits), role_keys.ROLES)
        return dict(zip(role_keys.ROLES, keys, strict=True))


def store_role_keys(conn, cycle_id, keys):
    """A second call for the same cycle fails on the primary key."""
    with conn.transaction():
        for role, k in keys.items():
            conn.execute(
                """INSERT INTO cycle_role_key (cycle_id, role, sign_public_key, sign_fingerprint, sign_private_key_enc)
                   VALUES (%s, %s, %s, %s, %s)""",
                (cycle_id, role, k["sign_public_key"], k["sign_fingerprint"], k["sign_private_key_enc"]),
            )


def list_cycle_keys(conn, cycle_id, email):
    """F1: the public keys + fingerprints of a launched cycle, only for a person who takes part in it."""
    return conn.execute(
        """SELECT k.role, k.sign_public_key, k.sign_fingerprint
             FROM cycle_role_key k JOIN cycle c ON c.id = k.cycle_id
            WHERE k.cycle_id = %s AND c.status = 'launched'
              AND EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = k.cycle_id
                           AND (lower(p.reviewer) = lower(%s) OR lower(p.reviewee) = lower(%s)))
            ORDER BY k.role""",
        (cycle_id, email, email),
    ).fetchall()


def get_signing_key(conn, cycle_id, role):
    return conn.execute(
        "SELECT sign_private_key_enc FROM cycle_role_key WHERE cycle_id = %s AND role = %s", (cycle_id, key_role(role))
    ).fetchone()


def find_issuance(conn, cycle_id, reviewer, reviewee, role):
    """B8: the existing issuance row (its stored reviewee and blinded-message hash) of an approved participant of
    a launched cycle."""
    return conn.execute(
        """SELECT i.reviewee, i.blinded_hash
             FROM issuance i JOIN cycle c ON c.id = i.cycle_id
             JOIN participant p ON (p.cycle_id, p.reviewer, p.reviewee, p.role)
                                 = (i.cycle_id, i.reviewer, i.reviewee, i.role)
            WHERE c.status = 'launched' AND p.approved
              AND (NOT c.owner_rules OR c.closes_at IS NULL OR c.closes_at > clock_timestamp())
              AND (p.done OR NOT form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role))
              AND i.cycle_id = %s AND lower(i.reviewer) = lower(%s)
              AND lower(i.reviewee) = lower(%s) AND i.role = %s""",
        (cycle_id, reviewer, reviewee, role),
    ).fetchone()


def claim_issuance(conn, cycle_id, reviewer, reviewee, role, blinded_hash) -> str | None:
    """D1/B2/B8: insert the issuance row (ids and the hash of the blinded message) if the reviewer is the approved
    participant of a launched cycle; returns the row's stored reviewee (B7: the ballot's metadata names it). None =
    not allowed (also for a declined form; the row lock makes a decline and an issuance wait for each other, 0094);
    a repeat raises UniqueViolation (issuance_one_ballot)."""
    cur = conn.execute(
        """INSERT INTO issuance (cycle_id, reviewer, reviewee, role, blinded_hash)
           SELECT p.cycle_id, p.reviewer, p.reviewee, p.role, %s
             FROM participant p JOIN cycle c ON c.id = p.cycle_id
            WHERE c.status = 'launched' AND p.approved
              AND (NOT c.owner_rules OR c.closes_at IS NULL OR c.closes_at > clock_timestamp())
              AND p.cycle_id = %s AND lower(p.reviewer) = lower(%s)
              AND lower(p.reviewee) = lower(%s) AND p.role = %s AND NOT p.declined
              AND NOT form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role)
              FOR SHARE OF p
           RETURNING reviewee""",
        (blinded_hash, cycle_id, reviewer, reviewee, role),
    )
    row = cur.fetchone()
    return None if row is None else row["reviewee"]


def set_declined(conn, cycle_id, reviewer, reviewee, role, declined: bool) -> bool:
    """Decline one own form, or take the decline back (0094 holds the rules). False = not allowed, nothing changed.
    Deliberately not audited: nobody is told who declined."""
    with conn.transaction():
        return conn.execute("SELECT set_ballot_declined(%s, %s, %s, %s, %s) AS ok",
                            (cycle_id, reviewer, reviewee, role, declined)).fetchone()["ok"]


def mark_done(conn, cycle_id, reviewer, reviewee, role) -> bool:
    """G5: flag one reviewer x reviewee x role as done. True only if the reviewer is on the cycle's
    participant list for that reviewee x role, the cycle is launched, and the permission to send was issued for it
    (so an answer may have been sent: the only case where a person may set the flag)."""
    cur = conn.execute(
        """UPDATE participant p SET done = true
             FROM cycle c
            WHERE c.id = p.cycle_id AND c.status = 'launched'
              AND p.cycle_id = %s AND lower(p.reviewer) = lower(%s)
              AND lower(p.reviewee) = lower(%s) AND p.role = %s
              AND EXISTS (SELECT 1 FROM issuance i WHERE i.cycle_id = p.cycle_id AND lower(i.reviewer) = lower(p.reviewer)
                           AND lower(i.reviewee) = lower(p.reviewee) AND i.role = p.role)""",
        (cycle_id, reviewer, reviewee, role),
    )
    return cur.rowcount > 0


def search_directory(conn, query, limit=30):
    """View-as picker: directory people matching a name or email fragment, with their
    surveys scopes. Names, emails and rights only; never answers."""
    like = "%" + str(query or "").strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return conn.execute(
        "SELECT d.work_email, d.display_name, COALESCE(array_agg(g.scope ORDER BY g.scope) "
        "FILTER (WHERE g.scope IS NOT NULL), '{}') AS scopes FROM directory d "
        "LEFT JOIN directory_grant g ON lower(g.email) = lower(d.work_email) "
        "WHERE d.work_email ILIKE %s OR d.display_name ILIKE %s "
        "GROUP BY d.work_email, d.display_name ORDER BY d.display_name LIMIT %s", (like, like, limit)).fetchall()


def audit_view_as(conn, action, actor, target):
    """Start / stop of a view-as session: who, as whom, when (cycle_audit; no cycle, no content)."""
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (NULL, %s, lower(%s), %s)",
                 (action, actor, "як " + str(target).lower()))
