"""Settings of the surveys web app (RULES W1/W2). Own env vars only. There is deliberately NO field for the main
host database DSN: the web process can only be pointed at the surveys database, as `surveys_web`."""
import os
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

from veilback.core.run_mode import run_mode

# Mirrors the host application's surveys scopes (RULES R1).
SURVEYS_SCOPES = frozenset({
    "surveys_admin", "surveys_hr", "surveys_ninebox", "surveys_key_holder", "surveys_exec",
})

SESSION_COOKIE_NAME = "surveys_session"  # W2
SESSION_COOKIE_PATH = "/app"  # W2: the browser never sends it to /b/*
SESSION_MAX_AGE_SECONDS = 8 * 3600
LOGIN_COOKIE_NAME = "surveys_login"  # W2: short-lived pre-auth nonce binding the OIDC state to the browser
LOGIN_COOKIE_MAX_AGE_SECONDS = 600


@dataclass(frozen=True)
class Settings:
    database_url: str  # the SURVEYS database, as surveys_web (checked on connect)
    entra_client_id: str
    entra_tenant_id: str
    entra_client_secret: str
    session_secret: str
    base_url: str  # e.g. https://surveys.example.com
    test_mode: bool = False  # the test-mode sign-in; never set on a real deployment
    dev_test_launch: bool = False  # real sign-in on dev, TEST cycles may launch
    view_as_admins: frozenset = frozenset()  # who may use «Переглянути як…» (dev / test mode only)
    impersonation: bool = False  # real-cycle mode (False): view-as is off whatever the allowlist says; dev / test opt in
    sync_max_age_seconds: int = 24 * 3600  # older directory / grant copies refuse privileged actions
    pulse_real_launch: bool = False  # real run mode only: a pulse wave may launch (off until an independent security review)
    test_keys: bool = False  # SURVEYS_TEST_KEYS=1: a TEST cycle may be launched with system-held keys (test/dev mode only)


TEST_DB_NAME = "surveys_dev"
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
_PROD_WORDS = ("prod", "production")


def prod_looking_reasons(env) -> list:
    """Why this environment looks like prod. Any hit refuses to start in test mode:
    an env-name var saying prod, a base URL that is not loopback, real Entra credentials present, or the
    prod database name `surveys`. The POC reaches the app only through a localhost tunnel (fake cycles)."""
    reasons = []
    for name in ("SURVEYS_ENV", "APP_ENV", "ENVIRONMENT", "DEPLOY_ENV"):
        if str(env.get(name, "")).strip().lower() in _PROD_WORDS:
            reasons.append(f"{name} says prod")
    base = urlsplit(env.get("SURVEYS_BASE_URL", ""))
    if (base.hostname or "") not in [h.strip("[]") for h in _LOOPBACK_HOSTS]:
        reasons.append("SURVEYS_BASE_URL is not a localhost URL")
    if env.get("SURVEYS_ENTRA_CLIENT_SECRET"):
        reasons.append("real Entra credentials are set")
    dbname = urlsplit(env.get("SURVEYS_WEB_DATABASE_URL", "")).path.lstrip("/")
    if dbname != TEST_DB_NAME:
        reasons.append(f"database is {dbname!r}, test mode only runs on {TEST_DB_NAME!r}")
    return reasons


ENV_DEV_TEST_LAUNCH = "SURVEYS_DEV_TEST_LAUNCH"
ENV_VIEW_AS_ADMINS = "SURVEYS_VIEW_AS_ADMINS"  # comma-separated emails: the only people who may view as someone else
ENV_IMPERSONATION = "SURVEYS_ALLOW_IMPERSONATION"  # "1" = view-as may exist (dev / test); default = real-cycle mode, off
ENV_SYNC_MAX_AGE = "SURVEYS_SYNC_MAX_AGE_SECONDS"  # default 86400
ENV_PULSE_REAL_LAUNCH = "SURVEYS_PULSE_REAL_LAUNCH"  # "1" = real run mode may launch a pulse wave; default off
ENV_TEST_KEYS = "SURVEYS_TEST_KEYS"  # "1" = system-held test keys may be chosen at launch; test / dev run mode only


def dev_test_launch_reasons(env, dsn_var="SURVEYS_WEB_DATABASE_URL") -> list:
    """Why SURVEYS_DEV_TEST_LAUNCH=1 must be refused: the flag is valid only on
    the dev database `surveys_dev` (the DSN of the process that reads it) and never beside an env-name var saying
    prod. Shared by the web settings and the aggregate/unlock jobs."""
    reasons = []
    for name in ("SURVEYS_ENV", "APP_ENV", "ENVIRONMENT", "DEPLOY_ENV"):
        if str(env.get(name, "")).strip().lower() in _PROD_WORDS:
            reasons.append(f"{name} says prod")
    dbname = urlsplit(env.get(dsn_var, "")).path.lstrip("/")
    if dbname != TEST_DB_NAME:
        reasons.append(f"database is {dbname!r}, the flag only runs on {TEST_DB_NAME!r}")
    return reasons


def load_settings(env=None) -> Settings:
    env = os.environ if env is None else env

    def need(name):
        value = env.get(name)
        if not value:
            raise RuntimeError(f"missing env var {name}")
        return value

    mode = run_mode(env)  # invalid or contradictory value: refuse to start
    dev_launch = mode == "dev"
    if dev_launch:
        reasons = dev_test_launch_reasons(env)
        if reasons:
            raise RuntimeError(f"{ENV_DEV_TEST_LAUNCH}=1 refused: " + "; ".join(reasons))
    view_as = frozenset(e.strip().lower() for e in env.get(ENV_VIEW_AS_ADMINS, "").split(",") if e.strip())
    test_mode = mode == "test"
    test_keys = env.get(ENV_TEST_KEYS) == "1"
    if test_keys and mode == "real":  # real mode refuses to start with it (launch and unlock re-check in Python too)
        raise RuntimeError(f"{ENV_TEST_KEYS}=1 refused: real run mode; only test mode or the dev host (surveys_dev)")
    impersonation = env.get(ENV_IMPERSONATION) == "1"
    if view_as and not impersonation:
        raise RuntimeError(f"{ENV_VIEW_AS_ADMINS} refused: real-cycle mode; set {ENV_IMPERSONATION}=1 on dev / test only")
    try:
        max_age = int(env.get(ENV_SYNC_MAX_AGE) or 24 * 3600)
        if max_age <= 0:
            raise ValueError
    except ValueError:
        raise RuntimeError(f"{ENV_SYNC_MAX_AGE} must be a positive number of seconds") from None
    if view_as and not (dev_launch or test_mode):  # view-as exists only on dev (surveys_dev) or in the local POC
        raise RuntimeError(f"{ENV_VIEW_AS_ADMINS} refused: only with {ENV_DEV_TEST_LAUNCH}=1 (surveys_dev) or test mode")
    if test_mode:
        reasons = prod_looking_reasons(env)
        if reasons:
            raise RuntimeError("SURVEYS_TEST_MODE=1 refused, environment looks like prod: " + "; ".join(reasons))
        return Settings(
            database_url=need("SURVEYS_WEB_DATABASE_URL"), entra_client_id="", entra_tenant_id="",
            entra_client_secret="", session_secret=need("SURVEYS_SESSION_SECRET"),
            base_url=need("SURVEYS_BASE_URL").rstrip("/"), test_mode=True, view_as_admins=view_as,
            impersonation=impersonation, sync_max_age_seconds=max_age, test_keys=test_keys,
        )
    tenant = need("SURVEYS_ENTRA_TENANT_ID")
    try:  # a concrete tenant GUID, never common/organizations/consumers
        uuid.UUID(tenant)
    except ValueError:
        raise RuntimeError("SURVEYS_ENTRA_TENANT_ID must be the tenant id (a GUID)") from None
    return Settings(
        database_url=need("SURVEYS_WEB_DATABASE_URL"),
        entra_client_id=need("SURVEYS_ENTRA_CLIENT_ID"),
        entra_tenant_id=tenant,
        entra_client_secret=need("SURVEYS_ENTRA_CLIENT_SECRET"),
        session_secret=need("SURVEYS_SESSION_SECRET"),
        base_url=need("SURVEYS_BASE_URL").rstrip("/"), dev_test_launch=dev_launch, view_as_admins=view_as,
        impersonation=impersonation, sync_max_age_seconds=max_age, test_keys=test_keys,
        pulse_real_launch=env.get(ENV_PULSE_REAL_LAUNCH) == "1",
    )
