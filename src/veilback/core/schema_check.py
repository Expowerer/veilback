"""The start check of the web app and the jobs: the database must hold every migration this code ships with. A newer
database (extra migrations) passes, so an upgrade applied first does not stop the running jobs.
`conn` is any psycopg connection (tuple or dict rows)."""
from importlib import resources

import psycopg

MIGRATIONS = resources.files("veilback") / "migrations"


class SchemaOutdated(RuntimeError):
    pass


def required() -> list[str]:
    return sorted(f.name for f in MIGRATIONS.iterdir() if f.name.endswith(".sql"))


def check(conn) -> None:
    try:
        row = conn.execute("SELECT schema_missing(%s::text[]) AS missing", (required(),)).fetchone()
    except psycopg.errors.UndefinedFunction:  # before 0340
        raise SchemaOutdated("the database is older than this code: apply the migrations first") from None
    missing = row["missing"] if isinstance(row, dict) else row[0]
    if missing:
        raise SchemaOutdated(f"the database is older than this code: apply the migrations first (from {missing[0]})")
