import json

import pytest

from people_sync import promote


def _profile(**kw):
    base = {
        "record_id": "facebook:r1",
        "platform": "facebook",
        "person_id": "p1",
        "location": "Testville, Michigan",
        "work": ["TestCo"],
        "birthday": "1990-01-02",
        "avatar_r2_key": "photos/records/facebook/r1-abc.jpg",
        "avatar_sha256": "abc",
        "scraped_at": "2026-09-08T00:00:00Z",
        "raw_r2_key": "profiles/facebook/captures/observation.json",
    }
    base.update(kw)
    return base


PEOPLE = {
    "p1": {"id": "p1", "name": "Test Person", "birthday": None, "slightly_known_birthday": None}
}


def test_plan_fills_every_empty_fact_with_one_op_each():
    ops = promote.plan([_profile()], PEOPLE, [], [], [], set())
    assert [(o.kind, o.value) for o in ops] == [
        ("location", "Testville, Michigan"),
        ("employment", "TestCo"),
        ("birthday", "1990-01-02"),
        ("photo", "photos/records/facebook/r1-abc.jpg"),
    ]


def test_plan_skips_what_the_estate_already_has():
    ops = promote.plan(
        [_profile()],
        {"p1": {**PEOPLE["p1"], "birthday": "1990-01-02"}},
        [{"person_id": "p1", "city": "testville michigan", "end": None}],
        [{"person_id": "p1", "company": "TESTCO", "end": None}],
        [{"person_id": "p1", "sha256": "abc"}],
        set(),
    )
    assert ops == []


def test_plan_reports_conflicts_instead_of_overwriting():
    ops = promote.plan(
        [_profile(birthday="1999-01-01")],
        {"p1": {**PEOPLE["p1"], "birthday": "1990-01-02"}},
        [{"person_id": "p1", "city": "Elsewhere", "end": None}],
        [],
        [],
        set(),
    )
    conflicts = [(o.kind, o.detail["field"], o.value) for o in ops if o.kind == "conflict"]
    assert conflicts == [
        ("conflict", "city", "Testville, Michigan"),
        ("conflict", "birthday", "1999-01-01"),
    ]


def test_plan_upgrades_a_year_unknown_birthday_and_takes_month_only_into_slightly_known():
    ops = promote.plan(
        [_profile(birthday="1990-01-02")],
        {"p1": {**PEOPLE["p1"], "birthday": "--01-02"}},
        [],
        [],
        [{"person_id": "p1", "sha256": "abc"}],
        set(),
    )
    assert [(o.kind, o.value) for o in ops if o.kind.startswith("birthday")] == [
        ("birthday", "1990-01-02")
    ]
    ops = promote.plan(
        [
            _profile(
                platform="partiful",
                record_id="partiful:u1",
                birthday="--08",
                location=None,
                work=None,
            )
        ],
        PEOPLE,
        [],
        [],
        [{"person_id": "p1", "sha256": "abc"}],
        set(),
    )
    assert [(o.kind, o.value) for o in ops] == [("birthday_month", "--08")]


def test_plan_is_idempotent_through_existing_edges():
    edges = {
        "people_sync_profiles:facebook:r1:loc:p1:facebook:r1",
        "people_sync_profiles:facebook:r1:emp:p1:facebook:r1",
        "people_sync_profiles:facebook:r1:p1:birthday",
    }
    ops = promote.plan([_profile()], PEOPLE, [], [], [{"person_id": "p1", "sha256": "abc"}], edges)
    assert ops == []


def test_apply_writes_rows_and_one_provenance_edge_per_value(mocker):
    inserts = mocker.patch("people_sync.promote.somadata.insert")
    sql = mocker.patch("people_sync.promote.somadata.sql")
    ops = promote.plan([_profile()], PEOPLE, [], [], [], set())

    counts = promote.apply(ops)

    assert counts == {"location": 1, "employment": 1, "birthday": 1, "photo": 1}
    tables = [c.args[0] for c in inserts.call_args_list]
    assert tables == ["person_locations", "person_employments", "person_photos", "provenance"]
    edges = inserts.call_args_list[-1].args[1]
    assert {e["to_kind"] for e in edges} == {
        "person_locations",
        "person_employments",
        "people",
        "person_photos",
    }
    assert all(
        e["from_kind"] == "takeout"
        and e["from_ref"] == "profiles/facebook/captures/observation.json"
        and e["rel"] == "evidence_of"
        for e in edges
    )
    birthday_edge = next(e for e in edges if e["to_kind"] == "people")
    assert birthday_edge["id"].startswith("takeout:") and birthday_edge["field"] == "birthday"
    assert json.loads(birthday_edge["detail"]) == {"cue": "1990-01-02", "confidence": "high"}
    assert "UPDATE people SET birthday = '1990-01-02'" in sql.call_args.args[0]


def test_run_dry_run_prints_the_plan_and_writes_nothing(mocker):
    mocker.patch("people_sync.promote.load_event_rows", return_value=[])
    mocker.patch(
        "people_sync.promote.load_state", return_value=([_profile()], PEOPLE, [], [], [], set())
    )
    inserts = mocker.patch("people_sync.promote.somadata.insert")
    mocker.patch("people_sync.promote.somadata.sql", return_value=[])  # never the real estate

    summary = promote.run(apply_writes=False)

    assert summary["planned"] == {"location": 1, "employment": 1, "birthday": 1, "photo": 1}
    assert summary["applied"] == {} and summary["conflicts"] == []
    inserts.assert_not_called()


def test_missing_capture_is_reported_and_apply_refuses_before_any_write(mocker):
    mocker.patch("people_sync.promote.load_event_rows", return_value=[])
    mocker.patch(
        "people_sync.promote.load_state",
        return_value=([_profile(raw_r2_key=None)], PEOPLE, [], [], [], set()),
    )
    insert = mocker.patch.object(promote.somadata, "insert")
    sql = mocker.patch.object(promote.somadata, "sql")
    summary = promote.run(apply_writes=True)
    assert summary["missing_evidence"] == ["facebook:r1"]
    assert summary["planned"] == summary["applied"] == {}
    with pytest.raises(ValueError, match="missing capture evidence"):
        promote.apply([promote.Op("birthday", "p1", "facebook:r1", "facebook", "--01-02")])
    insert.assert_not_called()
    writes = [c.args[0] for c in sql.call_args_list if not c.args[0].lstrip().startswith("SELECT")]
    assert writes == []


def test_legacy_evidence_is_reported_without_historical_rewrite(mocker):
    mocker.patch("people_sync.promote.load_event_rows", return_value=[])
    mocker.patch(
        "people_sync.promote.load_state",
        return_value=(
            [_profile(raw_r2_key=None)],
            PEOPLE,
            [],
            [],
            [],
            {"people_sync_profiles:facebook:r1:p1:birthday"},
        ),
    )
    insert = mocker.patch.object(promote.somadata, "insert")
    mocker.patch.object(promote.somadata, "sql", return_value=[])  # never the real estate
    summary = promote.run(apply_writes=True)
    assert summary["legacy"] == ["facebook:r1"]
    assert summary["applied"] == {}
    insert.assert_not_called()


def test_exact_capture_edges_make_planning_idempotent(mocker):
    insert = mocker.patch.object(promote.somadata, "insert")
    mocker.patch.object(promote.somadata, "sql", return_value=[])
    promote.apply(promote.plan([_profile()], PEOPLE, [], [], [], set()))
    edges = {e["id"] for e in insert.call_args.args[1]}
    assert promote.plan([_profile()], PEOPLE, [], [], [], edges) == []


def test_load_state_includes_capture_and_deleted_evidence(mocker):
    sql = mocker.patch.object(promote.somadata, "sql", return_value=[])
    promote.load_state()
    assert "p.raw_r2_key" in sql.call_args_list[0].args[0]
    query = sql.call_args_list[-1].args[0]
    assert "'takeout'" in query and "deleted_at IS NULL" not in query


def test_legacy_month_and_photo_are_not_recast_as_capture_evidence():
    ops = promote.plan(
        [_profile(location=None, work=None, birthday="--08")],
        PEOPLE,
        [],
        [],
        [],
        {
            "people_sync_profiles:facebook:r1:p1:slightly_known_birthday",
            "people_sync_profiles:facebook:r1:photo:p1:facebook:r1",
        },
    )
    assert ops == []


@pytest.mark.parametrize(
    "existing,field",
    [
        ({"birthday": "1999-03-05"}, "birthday"),
        ({"slightly_known_birthday": "--03"}, "slightly_known_birthday"),
    ],
)
def test_plan_flags_a_birthday_month_that_contradicts_what_is_known(existing, field):
    ops = promote.plan(
        [
            _profile(
                platform="partiful",
                record_id="partiful:u1",
                birthday="--02",
                location=None,
                work=None,
                avatar_r2_key=None,
            )
        ],
        {"p1": {**PEOPLE["p1"], **existing}},
        [],
        [],
        [],
        set(),
    )
    assert [(o.kind, o.value, o.detail["field"]) for o in ops] == [("conflict", "--02", field)]


def test_plan_takes_an_agreeing_birthday_month_silently():
    ops = promote.plan(
        [
            _profile(
                platform="partiful",
                record_id="partiful:u1",
                birthday="--02",
                location=None,
                work=None,
                avatar_r2_key=None,
            )
        ],
        {"p1": {**PEOPLE["p1"], "birthday": "--02-14"}},
        [],
        [],
        [],
        set(),
    )
    assert ops == []


def test_account_suggestions_list_what_a_partiful_profile_adds():
    profiles = [
        {
            "person_id": "p1",
            "record_id": "partiful:u1",
            "links": json.dumps(
                [
                    "https://www.instagram.com/Ex.Person/",
                    "https://www.snapchat.com/add/ex.snap",
                    "https://www.linkedin.com/in/ex-person-1/",
                    "https://www.tiktok.com/@ex.tok",
                ]
            ),
        }
    ]
    accounts = [{"person_id": "p1", "platform": "instagram", "handle": "ex.person"}]
    statuses = {"snapchat:ex.snap": "pending"}
    assert promote.account_suggestions(profiles, accounts, statuses) == [
        {
            "person_id": "p1",
            "platform": "snapchat",
            "handle": "ex.snap",
            "from_record": "partiful:u1",
            "ledger_record": "snapchat:ex.snap",
            "status": "pending",
        },
        {
            "person_id": "p1",
            "platform": "linkedin",
            "handle": "ex-person-1",
            "from_record": "partiful:u1",
            "ledger_record": None,
            "status": None,
        },
    ]


def test_plan_reports_a_job_that_differs_from_the_current_one_instead_of_adding_it():
    ops = promote.plan(
        [_profile(work=["OtherCo"])],
        PEOPLE,
        [],
        [{"person_id": "p1", "company": "TestCo", "end": None}],
        [],
        set(),
    )
    conflicts = [(o.detail["field"], o.value) for o in ops if o.kind == "conflict"]
    assert conflicts == [("company", "OtherCo")]
    assert not [o for o in ops if o.kind == "employment"]


@pytest.mark.parametrize(
    ("scraped", "known"),
    [
        ("Testville, Michigan, United States", "testville michigan"),
        ("Testville", "Testville, Michigan"),
    ],
)
def test_plan_treats_a_more_or_less_specific_form_of_a_known_value_as_known(scraped, known):
    ops = promote.plan(
        [_profile(location=scraped, work=["TestCo Labs Inc"])],
        PEOPLE,
        [{"person_id": "p1", "city": known, "end": None}],
        [{"person_id": "p1", "company": "TestCo Labs", "end": None}],
        [],
        set(),
    )
    assert [o.kind for o in ops if o.kind in ("location", "employment", "conflict")] == []


@pytest.mark.parametrize(
    ("scraped", "known"),
    [
        ("Testville, Michigan Metropolitan Area", "Testville, MI"),
        ("Greater Testville", "Testville, Michigan"),
        ("Greater Testville Area", "testville michigan"),
        ("New York City Metropolitan Area", "New York, New York"),
        ("New York, United States", "New York, New York"),
        ("Testville, Michigan, United States", "Testville, MI"),
        ("Washington, District of Columbia, United States", "Washington D.C."),
        ("Washington, DC", "washington d c"),
        ("New York City", "NY, NY"),
    ],
)
def test_plan_treats_a_metro_or_state_spelling_of_a_known_city_as_known(scraped, known):
    ops = promote.plan(
        [_profile(location=scraped)],
        PEOPLE,
        [{"person_id": "p1", "city": known, "end": None}],
        [],
        [],
        set(),
    )
    assert [o for o in ops if o.kind in ("location", "conflict")] == []


@pytest.mark.parametrize(
    ("scraped", "known"),
    [
        ("Greater Testville", "Othertown"),
        ("Othertown, Michigan, United States", "Testville, Michigan"),
        ("Testville, Ohio", "Testville, Michigan"),
        ("Testburg City", "Testburg, Michigan"),
        ("Washington, United Kingdom", "Washington D.C."),
    ],
)
def test_plan_still_reports_a_different_city_in_any_spelling(scraped, known):
    ops = promote.plan(
        [_profile(location=scraped)],
        PEOPLE,
        [{"person_id": "p1", "city": known, "end": None}],
        [],
        [],
        set(),
    )
    assert [(o.kind, o.value) for o in ops if o.kind in ("location", "conflict")] == [
        ("conflict", scraped)
    ]


def test_a_city_conflict_shows_the_stored_spellings():
    ops = promote.plan(
        [_profile(location="Othertown, Ohio")],
        PEOPLE,
        [{"person_id": "p1", "city": "Testville, Michigan", "end": None}],
        [],
        [],
        set(),
    )
    assert [o.detail["existing"] for o in ops if o.kind == "conflict"] == [["Testville, Michigan"]]


def test_run_limited_to_other_platforms_plans_no_partiful_events(mocker):
    rows = mocker.patch("people_sync.promote.load_event_rows", return_value=[])
    mocker.patch(
        "people_sync.promote.load_state", return_value=([_profile()], PEOPLE, [], [], [], set())
    )
    mocker.patch("people_sync.promote.somadata.sql", return_value=[])

    promote.run(apply_writes=False, platforms=("linkedin",))

    rows.assert_not_called()


def test_plan_skips_a_location_that_only_names_a_country():
    ops = promote.plan(
        [
            _profile(location="Testland"),
            _profile(record_id="linkedin:r2", person_id="p2", location="A, B, Testland"),
        ],
        {**PEOPLE, "p2": {**PEOPLE["p1"], "id": "p2"}},
        [{"person_id": "p1", "city": "Elsewhere", "end": None}],
        [],
        [],
        set(),
    )
    assert [(o.person_id, o.value) for o in ops if o.kind in ("location", "conflict")] == [
        ("p2", "A, B, Testland")
    ]


def _linkedin_run(mocker, eval_):
    mocker.patch("people_sync.promote.load_event_rows", return_value=[])
    profile = _profile(record_id="linkedin:r1", platform="linkedin", work=["TestCo"])
    mocker.patch(
        "people_sync.promote.load_state", return_value=([profile], PEOPLE, [], [], [], set())
    )
    mocker.patch("people_sync.promote.somadata.sql", return_value=[])
    mocker.patch(
        "people_sync.promote._read_capture",
        return_value=json.dumps({"payload": {"eval": eval_}}).encode(),
    )
    return promote.run(apply_writes=False, platforms=("linkedin",))


def test_a_linkedin_job_needs_a_capture_that_classified_it_as_a_company(mocker):
    assert "employment" not in _linkedin_run(mocker, {"orgs": ["TestCo"]})["planned"]
    assert _linkedin_run(mocker, {"companies": ["TestCo"]})["planned"]["employment"] == 1


def test_run_limited_to_kinds_plans_and_applies_only_those(mocker):
    mocker.patch("people_sync.promote.load_event_rows", return_value=[])
    mocker.patch(
        "people_sync.promote.load_state", return_value=([_profile()], PEOPLE, [], [], [], set())
    )
    mocker.patch("people_sync.promote.somadata.sql", return_value=[])
    applied = mocker.patch("people_sync.promote.apply", return_value={"photo": 1})

    summary = promote.run(apply_writes=True, kinds=("photo",))

    assert summary["planned"] == {"photo": 1}
    assert [o.kind for o in applied.call_args.args[0]] == ["photo"]


# --- remembered conflict decisions ---------------------------------------------

CONFLICTED = (
    [_profile(birthday="1999-01-01", avatar_sha256="abc")],
    {"p1": {**PEOPLE["p1"], "birthday": "1990-01-02"}},
    [{"id": "loc-old", "person_id": "p1", "city": "Elsewhere", "end": None}],
    [{"id": "emp-old", "person_id": "p1", "company": "OtherCo", "end": None}],
    [{"person_id": "p1", "sha256": "abc"}],
    set(),
)


def _decided_env(mocker, decisions=()):
    mocker.patch("people_sync.promote.load_event_rows", return_value=[])
    mocker.patch("people_sync.promote.load_state", return_value=CONFLICTED)
    mocker.patch("people_sync.promote.load_decisions", return_value=list(decisions))
    insert = mocker.patch("people_sync.promote.somadata.insert")
    sql = mocker.patch("people_sync.promote.somadata.sql", return_value=[])
    return insert, sql


def test_keep_soma_records_the_source_value_and_hides_the_conflict(mocker):
    insert, sql = _decided_env(mocker)
    result = promote.resolve("soma", fields=("city", "company"), apply_writes=True)
    assert sorted(c["field"] for c in result["resolved"]) == ["city", "company"]
    edges = insert.call_args.args[1]
    assert insert.call_args.args[0] == "provenance"
    assert all(
        e["rel"] == "mentions"
        and e["from_kind"] == "takeout"
        and e["from_ref"] == "profiles/facebook/captures/observation.json"
        and e["to_kind"] == "people"
        and e["to_ref"] == "p1"
        for e in edges
    )
    details = sorted((json.loads(e["detail"]) for e in edges), key=lambda d: d["field"])
    assert [(d["decision"], d["field"], d["cue"]) for d in details] == [
        ("keep-soma", "city", "Testville, Michigan"),
        ("keep-soma", "company", "TestCo"),
    ]
    assert not [q for q in (c.args[0] for c in sql.call_args_list) if q.startswith("UPDATE")]

    mocker.patch("people_sync.promote.load_decisions", return_value=details)
    left = promote.run()["conflicts"]
    assert [c["field"] for c in left] == ["birthday"]


def test_a_kept_conflict_reappears_when_the_source_value_changes(mocker):
    decision = {
        "decision": "keep-soma",
        "record_id": "facebook:r1",
        "field": "city",
        "cue": "Testville, Michigan",
    }
    _decided_env(mocker, [decision])
    assert "city" not in [c["field"] for c in promote.run()["conflicts"]]
    moved = (
        [{**CONFLICTED[0][0], "location": "Newtown, Ohio"}],
        *CONFLICTED[1:],
    )
    mocker.patch("people_sync.promote.load_state", return_value=moved)
    assert "city" in [c["field"] for c in promote.run()["conflicts"]]


def test_bulk_resolve_refuses_birthdays_without_one_record(mocker):
    insert, _ = _decided_env(mocker)
    with pytest.raises(ValueError, match="birthday"):
        promote.resolve("soma", apply_writes=True)
    with pytest.raises(ValueError, match="birthday"):
        promote.resolve("source", fields=("birthday",), platforms=("facebook",), apply_writes=True)
    insert.assert_not_called()
    result = promote.resolve("soma", record="facebook:r1", fields=("birthday",), apply_writes=True)
    assert [c["field"] for c in result["resolved"]] == ["birthday"]


def test_keep_source_closes_the_old_rows_and_writes_the_new_value_with_evidence(mocker):
    insert, sql = _decided_env(mocker)
    result = promote.resolve("source", fields=("city", "company"), apply_writes=True)
    assert len(result["resolved"]) == 2
    updates = [c.args[0] for c in sql.call_args_list if c.args[0].startswith("UPDATE")]
    assert any("person_locations SET end" in u and "'loc-old'" in u for u in updates)
    assert any("person_employments SET end" in u and "'emp-old'" in u for u in updates)
    tables = [c.args[0] for c in insert.call_args_list]
    assert tables == ["person_locations", "person_employments", "provenance"]
    loc = insert.call_args_list[0].args[1][0]
    assert loc["city"] == "Testville, Michigan" and loc["id"] != "loc-old"
    assert {e["rel"] for e in insert.call_args_list[-1].args[1]} == {"evidence_of"}


def test_keep_source_birthday_updates_the_person_field(mocker):
    _, sql = _decided_env(mocker)
    promote.resolve("source", record="facebook:r1", fields=("birthday",), apply_writes=True)
    assert any("UPDATE people SET birthday = '1999-01-01'" in c.args[0] for c in sql.call_args_list)


def test_resolve_dry_run_writes_nothing(mocker):
    insert, sql = _decided_env(mocker)
    result = promote.resolve("source", fields=("city",))
    assert [c["field"] for c in result["resolved"]] == ["city"] and result["applied"] == {}
    insert.assert_not_called()
    assert not [c for c in sql.call_args_list if not c.args[0].startswith("SELECT")]
