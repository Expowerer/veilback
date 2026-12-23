"""The one run mode of a process: real | test | dev. Single source for every dev/test gate.

SURVEYS_RUN_MODE = real | test | dev (unset = real).
  real  the only mode that may hold real answers: no dev fake fill, no dev launch shortcut, no 2-of-2 holders, no
        synthetic demo data, no test-only sign-in, no view-as, no outside-AI paraphrase.
  test  local demo (test sign-in, banner, demo data, TEST-named cycles).
  dev   real sign-in on the dev database, every cycle is test data (dev launch, fake fill, 2-of-2 holders).
Legacy aliases: SURVEYS_TEST_MODE=1 means test, SURVEYS_DEV_TEST_LAUNCH=1 means dev. An alias that contradicts the
explicit value (or the other alias) refuses to start. A cycle's name or a flag never turns a test/dev process into a
real one: the mode is read from the environment at start, nowhere else.
SURVEYS_REAL_CYCLES=1 (default off, real mode only) lets the web app LAUNCH a real cycle; every later step follows the stored
`cycle.real_run` (core/cycle_kind.py).
SURVEYS_MANUAL_SCORES=1 (default off, test and dev only: the web app refuses to start with it in real mode) lets HR
change an overall score by hand (calibration); any other value is off. A cycle launched as real never accepts a changed
score, whatever the process. Stored manual values stay marked and in use whatever the setting says. Pure: no I/O, no personal data in messages."""
import os

ENV_RUN_MODE = "SURVEYS_RUN_MODE"
ENV_TEST_MODE = "SURVEYS_TEST_MODE"  # legacy alias: "1" = test
ENV_DEV_TEST_LAUNCH = "SURVEYS_DEV_TEST_LAUNCH"  # legacy alias: "1" = dev

ENV_REAL_CYCLES = "SURVEYS_REAL_CYCLES"  # "1" = real cycles may be launched; real mode only, default off

ENV_MANUAL_SCORES = "SURVEYS_MANUAL_SCORES"  # "1" = HR may change a score by hand; default off, never real

REAL, TEST, DEV = "real", "test", "dev"
MODES = (REAL, TEST, DEV)

DEV_TEST_FEATURES = ("dev fake fill", "dev launch shortcuts", "2-of-2 holders", "demo data and test sign-in",
                     "view-as", "outside-AI paraphrase")


class RunModeError(RuntimeError):
    """Invalid or contradictory run mode: the process must not start (or the feature must refuse)."""


def run_mode(env=None) -> str:
    env = os.environ if env is None else env
    raw = env.get(ENV_RUN_MODE)
    explicit = None
    if raw is not None and raw.strip() != "":
        explicit = raw.strip().lower()
        if explicit not in MODES:
            raise RunModeError(f"{ENV_RUN_MODE} must be one of {'|'.join(MODES)}")
    legacy = [m for m, name in ((TEST, ENV_TEST_MODE), (DEV, ENV_DEV_TEST_LAUNCH)) if env.get(name) == "1"]
    if len(legacy) > 1:
        raise RunModeError(f"{ENV_TEST_MODE}=1 and {ENV_DEV_TEST_LAUNCH}=1 contradict each other")
    if explicit is None:
        return legacy[0] if legacy else REAL
    if legacy and legacy[0] != explicit:
        raise RunModeError(f"{ENV_RUN_MODE}={explicit} contradicts the legacy {legacy[0]} flag")
    return explicit


def real_cycles_enabled(env=None) -> bool:
    """The deployment switch for launching real cycles. On in a test/dev process = refuse to start."""
    env = os.environ if env is None else env
    if env.get(ENV_REAL_CYCLES) != "1":
        return False
    require_mode((REAL,), env, f"{ENV_REAL_CYCLES}=1")
    return True


def manual_scores_enabled(env=None) -> bool:
    """The deployment switch for changing a score by hand. Only "1" is on."""
    env = os.environ if env is None else env
    return env.get(ENV_MANUAL_SCORES) == "1"


def mode_for(test_mode: bool, dev_flag: bool) -> str:
    """The mode of an already-built Settings (test_mode / dev_test_launch)."""
    if test_mode and dev_flag:
        raise RunModeError("test mode and dev launch are both on")
    return TEST if test_mode else DEV if dev_flag else REAL


def require_mode(allowed, env=None, what="this feature") -> str:
    mode = run_mode(env)
    if mode not in allowed:
        raise RunModeError(f"{what} is refused in {mode} mode")
    return mode


def startup_line(mode: str, real_cycles: bool = False) -> str:
    """One log line: the effective mode, which dev/test features are off and whether real cycles may launch. No personal data."""
    if mode == REAL:
        return f"run mode: real; off: {', '.join(DEV_TEST_FEATURES)}; real cycle launch: {'on' if real_cycles else 'off'}"
    on = ("demo data and test sign-in, view-as, outside-AI paraphrase" if mode == TEST
          else "dev fake fill, dev launch shortcuts, 2-of-2 holders, view-as, AI paraphrase (no outside call unless SURVEYS_AI_PROVIDER=openrouter)")
    return f"run mode: {mode}; NOT a real-cycle mode; dev/test features on: {on}"
