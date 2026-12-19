import json
import re

from people_sync.match import letters, normalize, run_match


def _sql_router(people, pending):
    """Route somadata.sql() calls by table, same as a real backend would.
    Matched on a word boundary: `FROM people` is a prefix of
    `FROM people_sync_records`, so a plain substring test routes the ledger
    read to the people table."""

    def _fn(query):
        if re.search(r"\bFROM people\b", query):
            return people
        if re.search(r"\bFROM people_sync_records\b", query):
            return pending
        return []  # UPDATE statements have no rows to return

    return _fn


def test_normalize():
    assert normalize("  José  O'Brien-2 ") == "jose obrien"
    assert letters("José O'Brien") == "joseobrien"


def test_single_word_never_automatches(mocker):
    # person "Madonna" + record name "Madonna" -> suggested, not matched
    people = [
        {"id": "p1", "name": "Madonna", "first_name": None, "last_name": None, "nickname": None}
    ]
    pending = [
        {
            "id": "linkedin:m1",
            "source": "linkedin",
            "source_id": "m1",
            "handle": "m1",
            "name": "Madonna",
            "raw": json.dumps({"URL": "https://linkedin.com/in/m1"}),
        }
    ]
    sql = mocker.patch("people_sync.somadata.sql", side_effect=_sql_router(people, pending))
    ins = mocker.patch("people_sync.somadata.insert")

    out = run_match()

    ins.assert_not_called()
    updates = [c.args[0] for c in sql.call_args_list if c.args[0].startswith("UPDATE")]
    assert len(updates) == 1
    assert "suggested_person_id = 'p1'" in updates[0]
    assert "status" not in updates[0]
    assert "linkedin:m1" in updates[0]
    assert out == {"auto": 0, "suggested": 1, "left_pending": 0}


def test_ambiguous_two_people_stays_pending(mocker):
    # two people normalize to "test person" -> no auto, no suggestion
    people = [
        {
            "id": "p1",
            "name": "Test Person",
            "first_name": None,
            "last_name": None,
            "nickname": None,
        },
        {
            "id": "p2",
            "name": None,
            "first_name": "Test",
            "last_name": "Person",
            "nickname": None,
        },
    ]
    pending = [
        {
            "id": "facebook:f1",
            "source": "facebook",
            "source_id": "f1",
            "handle": None,
            "name": "Test Person",
            "raw": json.dumps({"name": "Test Person"}),
        }
    ]
    sql = mocker.patch("people_sync.somadata.sql", side_effect=_sql_router(people, pending))
    ins = mocker.patch("people_sync.somadata.insert")

    out = run_match()

    ins.assert_not_called()
    updates = [c.args[0] for c in sql.call_args_list if c.args[0].startswith("UPDATE")]
    assert updates == []
    assert out == {"auto": 0, "suggested": 0, "left_pending": 1}


def test_exact_unique_automatch_writes_account(mocker):
    # one person "Test Person", one linkedin record "Test Person"
    # -> status matched + person_accounts insert with url from raw
    people = [
        {
            "id": "p1",
            "name": "Test Person",
            "first_name": "Test",
            "last_name": "Person",
            "nickname": None,
        }
    ]
    pending = [
        {
            "id": "linkedin:t1",
            "source": "linkedin",
            "source_id": "t1",
            "handle": "t1",
            "name": "Test Person",
            "raw": json.dumps({"URL": "https://linkedin.com/in/t1"}),
        }
    ]
    sql = mocker.patch("people_sync.somadata.sql", side_effect=_sql_router(people, pending))
    ins = mocker.patch("people_sync.somadata.insert")

    out = run_match()

    updates = [c.args[0] for c in sql.call_args_list if c.args[0].startswith("UPDATE")]
    assert len(updates) == 1
    assert "status = 'matched'" in updates[0]
    assert "person_id = 'p1'" in updates[0]
    assert "linkedin:t1" in updates[0]

    assert ins.call_args.args[0] == "person_accounts"
    rows = ins.call_args.args[1]
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == "linkedin:p1:t1"
    assert row["person_id"] == "p1"
    assert row["platform"] == "linkedin"
    assert row["handle"] == "t1"
    assert row["url"] == "https://linkedin.com/in/t1"
    assert row["active"] == 1

    assert out == {"auto": 1, "suggested": 0, "left_pending": 0}


def test_record_side_ambiguity_stays_pending(mocker):
    # one person "Test Person", two pending records FROM THE SAME SOURCE both keying
    # to them -> which account is really theirs is ambiguous, so neither is touched:
    # no auto, no suggestion, both stay pending
    people = [
        {
            "id": "p1",
            "name": "Test Person",
            "first_name": "Test",
            "last_name": "Person",
            "nickname": None,
        }
    ]
    pending = [
        {
            "id": "linkedin:t1",
            "source": "linkedin",
            "source_id": "t1",
            "handle": "t1",
            "name": "Test Person",
            "raw": json.dumps({"URL": "https://linkedin.com/in/t1"}),
        },
        {
            "id": "linkedin:t2",
            "source": "linkedin",
            "source_id": "t2",
            "handle": "t2",
            "name": "Test Person",
            "raw": json.dumps({"URL": "https://linkedin.com/in/t2"}),
        },
    ]
    sql = mocker.patch("people_sync.somadata.sql", side_effect=_sql_router(people, pending))
    ins = mocker.patch("people_sync.somadata.insert")

    out = run_match()

    ins.assert_not_called()
    updates = [c.args[0] for c in sql.call_args_list if c.args[0].startswith("UPDATE")]
    assert updates == []
    assert out == {"auto": 0, "suggested": 0, "left_pending": 2}


def test_cross_source_records_both_automatch(mocker):
    # one person "Test Person" present in BOTH google and apple contacts.
    # Cross-source co-occurrence is confirmation, not ambiguity: both auto-link.
    people = [
        {
            "id": "p1",
            "name": "Test Person",
            "first_name": "Test",
            "last_name": "Person",
            "nickname": None,
        }
    ]
    pending = [
        {
            "id": "google_contacts:people/c1",
            "source": "google_contacts",
            "source_id": "people/c1",
            "handle": None,
            "name": "Test Person",
            "raw": json.dumps({"names": [{"displayName": "Test Person"}]}),
        },
        {
            "id": "apple_contacts:u1:ABPerson",
            "source": "apple_contacts",
            "source_id": "u1:ABPerson",
            "handle": None,
            "name": "Test Person",
            "raw": json.dumps({"name": "Test Person"}),
        },
    ]
    sql = mocker.patch("people_sync.somadata.sql", side_effect=_sql_router(people, pending))
    ins = mocker.patch("people_sync.somadata.insert")

    out = run_match()

    updates = [c.args[0] for c in sql.call_args_list if c.args[0].startswith("UPDATE")]
    assert len(updates) == 2
    assert all("status = 'matched'" in u and "person_id = 'p1'" in u for u in updates)

    rows = ins.call_args.args[1]
    assert sorted(r["platform"] for r in rows) == ["apple_contacts", "google_contacts"]
    assert {r["person_id"] for r in rows} == {"p1"}
    assert sorted(r["id"] for r in rows) == [
        "apple_contacts:p1:u1:ABPerson",
        "google_contacts:p1:people/c1",
    ]

    assert out == {"auto": 2, "suggested": 0, "left_pending": 0}


def test_partiful_records_match_by_instagram_handle_never_by_name(mocker):
    from people_sync import match

    def fake_sql(query):
        if "FROM people " in query:
            return [
                {
                    "id": "p1",
                    "name": "Some Body",
                    "first_name": "Some",
                    "last_name": "Body",
                    "nickname": None,
                },
                {
                    "id": "p2",
                    "name": "Test Person",
                    "first_name": "Test",
                    "last_name": "Person",
                    "nickname": None,
                },
            ]
        if "FROM people_sync_records" in query:
            return [
                {
                    "id": "partiful:u1",
                    "source": "partiful",
                    "source_id": "u1",
                    "handle": "u1",
                    "name": "Test Person",
                    "raw": '{"url": "https://partiful.com/u/u1", "instagram_handles": ["some.body"]}',
                }
            ]
        if "SELECT person_id, handle FROM person_accounts" in query:
            return [{"person_id": "p1", "handle": "some_body"}]
        return []

    sql = mocker.patch("people_sync.match.somadata.sql", side_effect=fake_sql)
    insert = mocker.patch("people_sync.match.somadata.insert")

    result = match.run_match()

    assert result["auto"] == 1
    updates = [c.args[0] for c in sql.call_args_list if "UPDATE" in c.args[0]]
    assert any("person_id = 'p1'" in u for u in updates)  # the handle owner, not the name-alike
    row = insert.call_args.args[1][0]
    assert row["platform"] == "partiful" and row["url"] == "https://partiful.com/u/u1"


def test_whatsapp_records_never_automatch_by_name(mocker):
    # a unique two-word name would auto-link for any other source; WhatsApp
    # evidence stays pending for the user's review, with no suggestion either
    people = [
        {"id": "p1", "name": "Ada Example", "first_name": None, "last_name": None, "nickname": None}
    ]
    pending = [
        {
            "id": "whatsapp:lid-1",
            "source": "whatsapp",
            "source_id": "lid-1",
            "handle": None,
            "name": "Ada Example",
            "raw": "{}",
        }
    ]
    sql = mocker.patch("people_sync.somadata.sql", side_effect=_sql_router(people, pending))
    ins = mocker.patch("people_sync.somadata.insert")

    out = run_match()

    ins.assert_not_called()
    assert not [c for c in sql.call_args_list if c.args[0].startswith("UPDATE")]
    assert out == {"auto": 0, "suggested": 0, "left_pending": 1}


def test_existing_account_is_skipped_and_rest_inserted(mocker):
    people = [
        {
            "id": f"p{i}",
            "name": f"Test {n}",
            "first_name": "Test",
            "last_name": n,
            "nickname": None,
        }
        for i, n in ((1, "Alpha"), (2, "Bravo"))
    ]
    pending = [
        {
            "id": f"linkedin:t{i}",
            "source": "linkedin",
            "source_id": f"t{i}",
            "handle": f"t{i}",
            "name": f"Test {n}",
            "raw": None,
        }
        for i, n in ((1, "Alpha"), (2, "Bravo"))
    ]
    route = _sql_router(people, pending)
    calls = []

    def sql(query):
        calls.append(query)
        if query.startswith("SELECT id FROM person_accounts"):
            return [{"id": "linkedin:p1:t1"}]
        return route(query)

    mocker.patch("people_sync.somadata.sql", side_effect=sql)
    ins = mocker.patch("people_sync.somadata.insert")

    out = run_match()

    assert [r["id"] for r in ins.call_args.args[1]] == ["linkedin:p2:t2"]
    assert out["auto"] == 2
    # ledger is only marked matched after the account insert succeeded
    first_update = next(i for i, q in enumerate(calls) if q.startswith("UPDATE"))
    assert ins.called and first_update > calls.index(
        next(q for q in calls if q.startswith("SELECT id FROM person_accounts"))
    )


def test_failed_account_insert_leaves_ledger_pending(mocker):
    people = [
        {
            "id": "p1",
            "name": "Test Person",
            "first_name": "Test",
            "last_name": "Person",
            "nickname": None,
        }
    ]
    pending = [
        {
            "id": "linkedin:t1",
            "source": "linkedin",
            "source_id": "t1",
            "handle": "t1",
            "name": "Test Person",
            "raw": None,
        }
    ]
    sql = mocker.patch("people_sync.somadata.sql", side_effect=_sql_router(people, pending))
    mocker.patch("people_sync.somadata.insert", side_effect=RuntimeError("boom"))
    import pytest

    with pytest.raises(RuntimeError):
        run_match()
    assert not [c for c in sql.call_args_list if c.args[0].startswith("UPDATE")]
