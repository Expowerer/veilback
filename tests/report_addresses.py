"""The tests name a report by the person it is about: `/app/reports/<cycle>/ann@x.test`. The app names it by a random key
(migration 0250), so every request of a `TestClient` to such an address is sent to the address with the key; a person
without a report gets a key nobody has. `client.as_typed = True` sends the address as it is written
(test_surveys_report_address.py: the addresses from before 0250)."""
import re
import uuid

import psycopg

WRITTEN = re.compile(r"^(/app/reports/[0-9a-fA-F-]{36}/)([^/?#]*(?:@|%40)[^/?#]*)(.*)$", re.S)


def key(conn, cycle_id, person) -> str:
    """`conn`: any connection to the test's database (the web role's or the superuser's, with or without dict rows)."""
    row = conn.execute("SELECT link_key FROM report WHERE cycle_id = %s AND lower(reviewee) = lower(%s)",
                       (str(cycle_id), person)).fetchone()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, person) if row is None else row["link_key"] if isinstance(row, dict) else row[0])


def path(conn, cycle_id, person) -> str:
    return f"/app/reports/{cycle_id}/{key(conn, cycle_id, person)}"


def sent(client, url):
    found = WRITTEN.match(str(url))
    connect = getattr(getattr(client.app, "state", None), "connect", None)
    if not found or connect is None or getattr(client, "as_typed", False):
        return url
    with connect() as conn:
        if not isinstance(conn, psycopg.Connection):
            return url
        head, person, tail = found.groups()
        return head + key(conn, head.split("/")[3], person.replace("%40", "@")) + tail


def install(monkeypatch, client_class):
    real = client_class.request
    monkeypatch.setattr(client_class, "request", lambda self, method, url, *a, **kw: real(self, method, sent(self, url), *a, **kw))
