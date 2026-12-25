"""The person a screen test signs in as, as the database knows an administrator (0207 asks it, not only the app)."""


def make(conn, email="ann@x.test"):
    """`conn` = the owner of the database. The person is added to the directory when missing."""
    conn.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                 (email, email.split("@")[0], "k-" + email))
    conn.execute("UPDATE directory SET person_key = %s WHERE lower(work_email) = %s AND person_key IS NULL", ("k-" + email, email))
    conn.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT %s, 'surveys_admin', person_key FROM directory "
                 "WHERE lower(work_email) = %s ON CONFLICT DO NOTHING", (email, email))
