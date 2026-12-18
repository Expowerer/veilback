"""Apply pending migrations (the packaged `veilback/migrations/*.sql`) to the surveys database.

Run inside the one-off `surveys-ops` compose service by the surveys CI deploy jobs
(`docker compose --profile surveys-ops run --rm surveys-ops python -m veilback.jobs.apply_migrations`).
Each file runs in ONE transaction together with its `schema_migrations` row (files carry no BEGIN/COMMIT);
already-applied files are skipped. Env: SURVEYS_OWNER_DATABASE_URL (never printed). The four roles stay NOLOGIN
here; LOGIN + password is a one-time ops step.
"""
import os
import sys
from importlib import resources

import psycopg

from veilback.core import db_guard, protocol

MIGRATIONS = resources.files("veilback") / "migrations"  # package data, also inside a wheel


ENV_OWNER_ROLE = "SURVEYS_OWNER_ROLE"


def check_owner_role(conn, env=None) -> None:
    """Refuse DDL unless current_user is the expected owner: env SURVEYS_OWNER_ROLE when set, else the owner of the
    connected database. A tool pointed at some other login never runs a migration."""
    env = os.environ if env is None else env
    who = conn.execute("SELECT current_user").fetchone()[0]
    expected = (env.get(ENV_OWNER_ROLE) or "").strip()
    if not expected:
        expected = conn.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"
                                ).fetchone()[0]
    if who != expected:
        raise RuntimeError(f"migrations must run as the owner role {expected!r}, not {who!r}")


def main() -> int:
    if any(a in ('-h', '--help') for a in sys.argv[1:]):
        print(__doc__)
        return 0
    files = sorted((f for f in MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    if not files:
        print(f"no migrations under {MIGRATIONS}", file=sys.stderr)
        return 1
    with db_guard.connect(os.environ["SURVEYS_OWNER_DATABASE_URL"], autocommit=True) as conn:
        check_owner_role(conn)  # before any DDL
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (filename text PRIMARY KEY, "
                     "applied_at timestamptz NOT NULL DEFAULT now())")
        done = {r[0] for r in conn.execute("SELECT filename FROM schema_migrations")}
        ns = protocol.namespace()  # the host's crypto label namespace; 0044 seeds protocol_config from it
        for f in files:
            if f.name in done:
                continue
            with conn.transaction():
                conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (ns,))
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s) ON CONFLICT DO NOTHING", (f.name,))
            print(f"applied {f.name}")
        protocol.check_db(conn)  # refuses when the database was seeded with another namespace
    print("surveys migrations done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
