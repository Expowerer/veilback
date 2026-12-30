"""Settings of the surveys web app (RULES W1/W2). Own env vars only. There is deliberately NO field for the main
host database DSN: the web process can only be pointed at the surveys database, as `surveys_web`."""
import os
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

from veilback.core.run_mode import ENV_MANUAL_SCORES, ENV_REAL_CYCLES, manual_scores_enabled, real_cycles_enabled, run_mode

# Mirrors the host application's surveys scopes (RULES R1).
SURVEYS_SCOPES = frozenset({
    "surveys_admin", "surveys_hr", "surveys_ninebox", "surveys_key_holder", "surveys_exec",
    "surveys_pulse",  # administers pulse waves (0285), apart from the 360 administrator right
    "surveys_scores",  # changes the weights and levels of the scores, beside the administrator right
    "surveys_security",  # confirms an anonymity rule for real cycles (0325); not beside surveys_admin or surveys_hr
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
    test_keys: bool = False  # SURVEYS_TEST_KEYS=1: a TEST cycle may be launched with system-held keys (test/dev mode only)
    real_cycles: bool = False  # SURVEYS_REAL_CYCLES=1: a real 360 cycle may be LAUNCHED (real mode only); later steps follow cycle.real_run
    manual_scores: bool = False  # SURVEYS_MANUAL_SCORES=1: HR may change a score by hand (calibration)
    announce_place: str = ""  # SURVEYS_ANNOUNCE_PLACE: where the holders post the cycle code (plain text shown to staff)
    support_contact: str = ""  # SURVEYS_SUPPORT_CONTACT: who to write to about a problem (plain text shown to everyone)
    support_response: str = ""  # SURVEYS_SUPPORT_RESPONSE: the promised reaction time (plain text), shown beside it
    pulse_segments: bool = False  # SURVEYS_PULSE_SEGMENTS=1: a pulse wave launched now also gets results by department (test/dev)
    share_links: bool = False  # SURVEYS_SHARE_LINKS=1: a published report may be passed to another person by link
    test_fill: bool = False  # SURVEYS_TEST_FILL=1: the buttons that fill forms with test answers (test/dev mode only)
    act_as_admins: frozenset = frozenset()  # who may use «Діяти як…»; not empty only with SURVEYS_ACT_AS=1 (test/dev mode)
    act_as_seconds: int = 7200  # SURVEYS_ACT_AS_SECONDS: how long one acting lasts
    assistant: bool = False  # SURVEYS_ASSISTANT=1: a person may connect their own assistant (read-only, scores only)
    # SURVEYS_TEAM_REPORTS, a manager's team report: "1" = every cycle (True), unset = cycles made from 0315 on (None),
    # anything else = off (False)
    team_reports: bool | None = None
    trial: bool = False  # SURVEYS_TRIAL=1: «Спробувати на собі», a trial cycle of made-up data (any run mode)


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
ENV_PULSE_REAL_LAUNCH = "SURVEYS_PULSE_REAL_LAUNCH"  # retired: "1" refuses to start in real mode (a pulse wave is test / dev only)
ENV_TEST_KEYS = "SURVEYS_TEST_KEYS"  # "1" = system-held test keys may be chosen at launch; test / dev run mode only
ENV_MASTER_KEY = "SURVEYS_MASTER_KEY"
ENV_ANNOUNCE_PLACE = "SURVEYS_ANNOUNCE_PLACE"
ENV_SUPPORT_CONTACT = "SURVEYS_SUPPORT_CONTACT"
ENV_SUPPORT_RESPONSE = "SURVEYS_SUPPORT_RESPONSE"
ENV_PULSE_SEGMENTS = "SURVEYS_PULSE_SEGMENTS"  # "1" = pulse results by department; test / dev run mode only


ENV_TEST_FILL = "SURVEYS_TEST_FILL"  # "1" = test-fill buttons; default off in every mode, test / dev run mode only
ENV_SHARE_LINKS = "SURVEYS_SHARE_LINKS"  # "1" = report links on; default off. The mail sender reads it too


ENV_ACT_AS = "SURVEYS_ACT_AS"  # "1" = «Діяти як…» may exist; default off, test / dev run mode only
ENV_ACT_AS_ADMINS = "SURVEYS_ACT_AS_ADMINS"  # comma-separated emails: the only people who may act as someone else
ENV_ACT_AS_SECONDS = "SURVEYS_ACT_AS_SECONDS"  # default 7200, 60..28800 (the database holds the same limits)
ENV_ASSISTANT = "SURVEYS_ASSISTANT"  # "1" = personal assistant connections; default off
ENV_TEAM_REPORTS = "SURVEYS_TEAM_REPORTS"  # the manager's team report: unset = new cycles, "1" = all, "0" = off
ENV_TRIAL = "SURVEYS_TRIAL"  # "1" = the trial cycle on yourself; default off. Not tied to any test or dev setting


def act_as_settings(env, mode) -> dict:
    """The fields of «Діяти як…» (docs/test-mode.md). Any of it in real mode, or a list without the switch, refuses to start."""
    on = env.get(ENV_ACT_AS) == "1"
    admins = frozenset(e.strip().lower() for e in env.get(ENV_ACT_AS_ADMINS, "").split(",") if e.strip())
    if (on or admins) and mode == "real":
        raise RuntimeError(f"{ENV_ACT_AS} / {ENV_ACT_AS_ADMINS} refused: real run mode; only test mode or the dev host (surveys_dev)")
    if admins and not on:
        raise RuntimeError(f"{ENV_ACT_AS_ADMINS} refused: set {ENV_ACT_AS}=1 too")
    raw = str(env.get(ENV_ACT_AS_SECONDS) or 7200).strip()
    if not raw.isdecimal() or not 60 <= int(raw) <= 28800:
        raise RuntimeError(f"{ENV_ACT_AS_SECONDS} must be 60 to 28800")
    return {"act_as_admins": admins, "act_as_seconds": int(raw)}


def share_links_enabled(env) -> bool:
    return env.get(ENV_SHARE_LINKS) == "1"


def share_links_on(request) -> bool:
    """What a screen asks: an app that was not told (a screen registered on its own) has report links off."""
    return getattr(request.app.state, "share_links", False)


def pulse_segments_enabled(env) -> bool:
    return env.get(ENV_PULSE_SEGMENTS) == "1"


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


def real_cycles_reasons(env) -> list:
    """Why SURVEYS_REAL_CYCLES=1 must be refused in a real-mode process: a launch encrypts the signing keys under the master
    key, and `surveys_dev` holds test data only. An unreadable database name refuses too. No DSN in the text."""
    from psycopg import Error, conninfo
    reasons = []
    if not env.get(ENV_MASTER_KEY):
        reasons.append(f"{ENV_MASTER_KEY} is not set")
    try:
        dbname = conninfo.conninfo_to_dict(env.get("SURVEYS_WEB_DATABASE_URL", "")).get("dbname")
    except Error:
        dbname = None
    if not dbname:
        reasons.append("SURVEYS_WEB_DATABASE_URL does not name its database")
    elif dbname == TEST_DB_NAME:
        reasons.append(f"database is {TEST_DB_NAME!r}")
    return reasons


def _switch(value) -> "bool | None":
    """SURVEYS_TEAM_REPORTS: unset = None, "1" = True, anything else = False."""
    return None if value is None or value == "" else value == "1"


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
    if env.get(ENV_PULSE_REAL_LAUNCH) == "1" and mode == "real":
        raise RuntimeError(f"{ENV_PULSE_REAL_LAUNCH}=1 refused: a pulse wave runs only in test or dev mode")
    if manual_scores_enabled(env) and mode == "real":  # a real cycle's scores are never changed by hand
        raise RuntimeError(f"{ENV_MANUAL_SCORES}=1 refused: real run mode; only test mode or the dev host (surveys_dev)")
    test_fill = env.get(ENV_TEST_FILL) == "1"
    if test_fill and mode == "real":
        raise RuntimeError(f"{ENV_TEST_FILL}=1 refused: real run mode; only test mode or the dev host (surveys_dev)")
    act_as = act_as_settings(env, mode)
    pulse_segments = pulse_segments_enabled(env)
    if pulse_segments and mode == "real":
        raise RuntimeError(f"{ENV_PULSE_SEGMENTS}=1 refused: real run mode; only test mode or the dev host (surveys_dev)")
    real_cycles = real_cycles_enabled(env)  # on in test / dev: refuses to start
    if real_cycles and (reasons := real_cycles_reasons(env)):
        raise RuntimeError(f"{ENV_REAL_CYCLES}=1 refused: " + "; ".join(reasons))
    trial = env.get(ENV_TRIAL) == "1"
    if trial and not env.get(ENV_MASTER_KEY):  # the system holds the trial's throw-away keys under it
        raise RuntimeError(f"{ENV_TRIAL}=1 refused: {ENV_MASTER_KEY} is not set")
    announce_place = (env.get(ENV_ANNOUNCE_PLACE) or "").strip()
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
            announce_place=announce_place, pulse_segments=pulse_segments, manual_scores=manual_scores_enabled(env),
            share_links=share_links_enabled(env), test_fill=test_fill, assistant=env.get(ENV_ASSISTANT) == "1", **act_as,
            team_reports=_switch(env.get(ENV_TEAM_REPORTS)), trial=trial,
            support_contact=(env.get(ENV_SUPPORT_CONTACT) or "").strip(),
            support_response=(env.get(ENV_SUPPORT_RESPONSE) or "").strip(),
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
        real_cycles=real_cycles, announce_place=announce_place, pulse_segments=pulse_segments,
        manual_scores=manual_scores_enabled(env),
        share_links=share_links_enabled(env), test_fill=test_fill, assistant=env.get(ENV_ASSISTANT) == "1", **act_as,
        team_reports=_switch(env.get(ENV_TEAM_REPORTS)), trial=trial,
        support_contact=(env.get(ENV_SUPPORT_CONTACT) or "").strip(),
        support_response=(env.get(ENV_SUPPORT_RESPONSE) or "").strip(),
    )
