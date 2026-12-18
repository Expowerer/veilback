"""lifecycle without a DB: identity validation for the abandon (C4)."""
import uuid

import pytest

from veilback.jobs import lifecycle


# rule: C4
def test_c4_identities_are_work_emails_and_must_differ():
    assert lifecycle.validate_identity(" Ceo@Example.test ", "holder") == "ceo@example.test"
    for bad in ("", "nobody", "a b@x", "a@b@c"):
        with pytest.raises(lifecycle.LifecycleError):
            lifecycle.validate_identity(bad, "holder")
    with pytest.raises(lifecycle.LifecycleError, match="different"):
        lifecycle.abandon_cycle(None, str(uuid.uuid4()), admin="a@x.com", holder="A@x.com")
