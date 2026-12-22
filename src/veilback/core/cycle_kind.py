"""The one test-cycle predicate (RULES K10.1). A cycle counts as a test cycle when its name starts with
TEST, or when the process runs with the dev flag SURVEYS_DEV_TEST_LAUNCH (valid only on `surveys_dev`; the app and the
jobs refuse the flag elsewhere): on dev every cycle is test data. Prod and the localhost test mode have no dev flag, so
there the name rule stays as it was. Pure, no imports: shared by veilback.web and jobs/surveys."""

TEST_CYCLE_PREFIX = "TEST"


def is_test_cycle(name, dev_flag: bool = False) -> bool:
    return bool(dev_flag) or str(name).startswith(TEST_CYCLE_PREFIX)


# --- which cycle a process may launch, and which launched cycle it may act on. Both answer None (admitted) or the refusal text.
TEST_ONLY = "Лише для тестових циклів у POC"
REAL_CYCLES_OFF = "Реальні цикли вимкнено в налаштуваннях сервера"
REAL_360_ONLY = "Реальний запуск можливий лише для циклу 360 зі справжніми тримачами ключів"
NOT_A_REAL_CYCLE = "Цей цикл запущено не як реальний, у робочому режимі дії з ним недоступні"
REAL_CYCLE_HERE = "Це реальний цикл: у тестовому режимі дії з ним недоступні"


def launch_refusal(cycle, mode: str, real_cycles: bool = False) -> str | None:
    """May this process LAUNCH the cycle? Real mode: only with the deployment setting on, only kind '360', never with test
    keys (the launch step then stores `real_run`). Test / dev: the test-cycle rule above, never a cycle marked real.
    `cycle` needs name, kind, real_run, test_keys: a query that forgot a column fails here instead of admitting."""
    real_run, kind, test_keys = cycle["real_run"], cycle["kind"], cycle["test_keys"]
    if mode != "real":
        return step_refusal(cycle, mode)
    if not real_cycles:
        return REAL_CYCLES_OFF
    return REAL_360_ONLY if kind != "360" or test_keys else None


def step_refusal(cycle, mode: str) -> str | None:
    """May this process take a LATER step (ballots, close, unlock, results, receipts) on an already launched cycle? Real mode:
    only a cycle launched as real; the name and the deployment setting play no part, so switching the setting off strands
    nothing. Test / dev: the test-cycle rule, and never a real cycle. `cycle` needs name and real_run."""
    if mode not in ("real", "test", "dev"):
        raise ValueError("unknown run mode")
    real_run = cycle["real_run"]
    if mode == "real":
        return None if real_run else NOT_A_REAL_CYCLE
    if real_run:
        return REAL_CYCLE_HERE
    return None if is_test_cycle(cycle["name"], mode == "dev") else TEST_ONLY
