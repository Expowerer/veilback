"""RULES W6: Zoho People records -> directory rows. Synthetic records only."""
from veilback.core.directory import (
    assign_person_keys, build_ambiguous, build_directory, build_mismatches, is_test_profile)
from veilback.jobs.directory_sync import bind_grants


def rec(email, status="Active", name="Pat Doe", mgr=None, dept="Eng", **kw):
    r = {"EmailID": email, "Employeestatus": status, "Full_Name_EN": name, "Department": dept,
         "Zoho_ID": f"z-{email}" if email else ""}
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
    assert [r[:4] for r in rows] == [("ann.lee@x.test", "Ann Lee", "boss@x.test", "Sales"),
                                     ("c@x.test", "Pat Doe", "ann.lee@x.test", "Eng"),
                                     ("self@x.test", "Pat Doe", None, None)]


def test_w6_same_record_twice_collapses_but_a_rehire_is_flagged_not_adopting():  # rule: W6
    same = build_directory([rec("a@x.test", name="One", Zoho_ID="1"), rec("A@x.test", name="Two", Zoho_ID="1")])
    assert [(r[0], r[4], r[5]) for r in same] == [("a@x.test", "1", True)]
    rehire = build_directory([rec("a@x.test", "Resigned", name="Old", Zoho_ID="old"), rec("a@x.test", name="New", Zoho_ID="new")])
    assert [(r[0], r[1], r[5]) for r in rehire] == [("a@x.test", "New", False)]  # may not inherit the old history


def test_w6_two_active_people_on_one_address_are_not_merged_and_get_no_row():  # rule: W6
    recs = [rec("a@x.test", name="One", Zoho_ID="1"), rec("a@x.test", name="Two", Zoho_ID="2"), rec("b@x.test")]
    assert [r[0] for r in build_directory(recs)] == ["b@x.test"]
    assert build_ambiguous(recs) == [("a@x.test", "One", "ambiguous_address")]
    assert build_ambiguous([rec("c@x.test", Zoho_ID="")]) == [("c@x.test", "Pat Doe", "no_source_id")]
    assert build_directory([rec("c@x.test", Zoho_ID="")]) == []


def test_w6_numeric_source_id_as_zoho_people_sends_it():  # rule: W6
    # Zoho People returns `Zoho_ID` as an int; a str-only read dropped every person (empty directory, sync refused).
    rows = build_directory([rec("a@x.test", Zoho_ID=412345000001234567)])
    assert [(r[0], r[4]) for r in rows] == [("a@x.test", "412345000001234567")]
    assert build_directory([rec("b@x.test", Zoho_ID=None, Record_ID="412345000009")])[0][4] == "412345000009"
    assert build_directory([rec("c@x.test", Zoho_ID=True)]) == []
    assert build_ambiguous([rec("c@x.test", Zoho_ID=True)]) == [("c@x.test", "Pat Doe", "no_source_id")]


def test_w6_rename_keeps_the_key_reused_address_gets_a_new_one():  # rule: W6
    rows = build_directory([rec("new.name@x.test", Zoho_ID="7")])
    keys, new = assign_person_keys(rows, {"7": "p:7"}, {})
    assert keys[0][0] == "new.name@x.test" and keys[0][4] == "p:7" and new == []  # same record, new address
    reused = build_directory([rec("a@x.test", Zoho_ID="9")])  # address of person 7's old row, different record
    keys, new = assign_person_keys(reused, {"7": "p:7"}, {"a@x.test": "p:7"})
    assert keys[0][4] == "p:9" and new == [("9", "p:9")]


def test_w6_first_sync_adopts_the_provisional_key_only_for_a_unique_address():  # rule: W6
    only = build_directory([rec("a@x.test", Zoho_ID="1")])
    assert assign_person_keys(only, {}, {"a@x.test": "legacy:a@x.test"})[0][0][4] == "legacy:a@x.test"
    rehire = build_directory([rec("a@x.test", "Resigned", Zoho_ID="0"), rec("a@x.test", Zoho_ID="1")])
    assert assign_person_keys(rehire, {}, {"a@x.test": "legacy:a@x.test"})[0][0][4] == "p:1"  # ambiguous rehire


def test_w4_a_grant_stays_with_the_person_it_was_issued_to():  # rule: W4
    grants = [("a@x.test", "surveys_hr"), ("b@x.test", "surveys_hr"), ("n@x.test", "surveys_hr")]
    rows, withheld = bind_grants(grants, {"a@x.test": "p:9", "b@x.test": "p:2", "n@x.test": "p:5"},
                                 {("a@x.test", "surveys_hr"): "p:7", ("b@x.test", "surveys_hr"): "p:2"})
    assert withheld == 1
    assert rows == [("a@x.test", "surveys_hr", "p:7"),   # address now belongs to p:9: the grant matches nobody
                    ("b@x.test", "surveys_hr", "p:2"), ("n@x.test", "surveys_hr", "p:5")]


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
