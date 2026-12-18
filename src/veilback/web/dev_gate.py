"""Dev-only sign-in gate: with SURVEYS_DEV_TEST_LAUNCH on, only people who hold at
least one `surveys_*` grant (the synced `directory_grant` copy, `repo.get_scopes`) may sign in or stay signed in.
Flag off = no query, no effect (prod unchanged)."""

DENIED_MESSAGE = "Доступ до тестування на dev лише для учасників тесту"


def denied_message(settings, repo, conn, email):
    """The refusal text when the dev gate rejects this email, else None."""
    if not settings.dev_test_launch:
        return None
    return None if repo.get_scopes(conn, email) else DENIED_MESSAGE
