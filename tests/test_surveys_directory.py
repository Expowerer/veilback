"""RULES W6: Zoho People records -> directory rows. Synthetic records only."""
from veilback.core.directory import build_directory, build_mismatches, is_test_profile


def rec(email, status="Active", name="Pat Doe", mgr=None, dept="Eng", **kw):
    r = {"EmailID": email, "Employeestatus": status, "Full_Name_EN": name, "Department": dept}
    if mgr:
        r["Reporting_To.MailID"] = mgr
    return {**r, **kw}


def test_w6_only_active_and_part_time_are_in():  # rule: W6
    out = [rec("a@x.test"), rec("b@x.test", "Part-time"), rec("c@x.test", "Military leave"),
           rec("d@x.test", "Maternity leave"), rec("e@x.test", "Sabbatical leave"), rec("f@x.test", "Terminated"),
           rec("g@x.test", "Resigned"), rec("h@x.test", "Deceased"), rec("i@x.test", None)]
    assert [r[0] for r in build_directory(out)] == ["a@x.test", "b@x.test"]


def test_w6_fields_lowercase_manager_flat_or_nested_and_self_manager_dropped():  # rule: W6
    rows = build_directory([
        rec("Ann.Lee@X.test", name=" Ann Lee ", mgr="Boss@X.test", dept="Sales"),
        rec("c@x.test", Reporting_To={"MailID": "ann.lee@x.test", "ID": "1"}),
        rec("self@x.test", mgr="self@x.test", dept=" ")])
    assert rows == [("ann.lee@x.test", "Ann Lee", "boss@x.test", "Sales"),
                    ("c@x.test", "Pat Doe", "ann.lee@x.test", "Eng"),
                    ("self@x.test", "Pat Doe", None, None)]


def test_w6_rehire_two_records_dedupe_by_email_keeping_the_active_one():  # rule: W6
    rows = build_directory([rec("a@x.test", "Resigned", name="Old"), rec("A@x.test", "Active", name="New")])
    assert rows == [("a@x.test", "New", None, "Eng")]


def test_w6_test_profiles_are_filtered():  # rule: W6
    assert is_test_profile(rec(None)) and is_test_profile(rec("not-an-email"))
    assert is_test_profile(rec("zed@x.test", name="Zed Testman"))
    assert is_test_profile(rec("test.user2@x.test")) and is_test_profile(rec("qa1@x.test", name="Test"))
    assert not is_test_profile(rec("a@x.test", name="Contest Winner"))
    assert not is_test_profile(rec("a@x.test", name="Pat Doe"))
    assert is_test_profile(rec("a@other.test"), ["x.test"]) and not is_test_profile(rec("a@x.test"), ["X.test"])


def test_w6_mismatch_list_is_active_people_who_never_signed_in():  # rule: W6
    rows = build_directory([rec("a@x.test", name="A"), rec("b@x.test", name="B")])
    assert build_mismatches(rows, ["A@x.test"]) == [("b@x.test", "B", "never_signed_in")]
