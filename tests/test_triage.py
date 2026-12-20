import json

import pytest

from people_sync import cli, reconcile, triage


def _raw(events=("e1",), handles=()):
    return json.dumps(
        {
            "events": [{"id": e, "title": f"Party {e}", "capture_key": f"k-{e}"} for e in events],
            "instagram_handles": list(handles),
        }
    )


def _row(rid="partiful:u1", **kw):
    return {"id": rid, "source": "partiful", "status": "pending", "raw": _raw(**kw)}


def test_a_guest_with_one_shared_event_and_no_tie_stays_quiet():
    assert triage.ties(json.loads(_raw()), set(), set(), 2) == []


def test_two_shared_events_or_a_known_instagram_handle_is_a_tie():
    assert triage.ties(json.loads(_raw(events=("e1", "e2"))), set(), set(), 2) == [
        "shares 2 events with you"
    ]
    assert triage.ties(json.loads(_raw(events=("e1", "e2"))), set(), set(), 3) == []
    held = triage.ties(json.loads(_raw(handles=("Ex.Ample",))), {"example"}, set(), 2)
    assert held == ["Instagram @ex.ample is on a person in People"]
    followed = triage.ties(json.loads(_raw(handles=("ex_ample",))), set(), {"example"}, 2)
    assert followed == ["Instagram @ex_ample is in your Instagram records"]


def test_screen_counts_quiet_guests_and_hides_unchanged_unknowns():
    rows = [
        _row("partiful:quiet"),
        _row("partiful:tied", events=("e1", "e2")),
        _row("partiful:asked", events=("e1", "e2")),
        _row("partiful:changed", events=("e1", "e2", "e3")),
    ]
    asked = triage.fingerprint(json.loads(rows[2]["raw"]), ["shares 2 events with you"])
    before = triage.fingerprint(json.loads(_raw(events=("e1", "e2"))), ["shares 2 events with you"])
    surfaced, counts = triage.screen(
        rows, set(), set(), {"partiful:asked": asked, "partiful:changed": before}, 2
    )
    assert counts == {"quiet_guests": 1, "unknown_hidden": 1}
    assert set(surfaced) == {"partiful:tied", "partiful:changed"}
    assert "resurfaced" not in surfaced["partiful:tied"]
    assert surfaced["partiful:changed"]["resurfaced"] == ["new shared event: Party e3"]


def test_queue_drops_quiet_and_unknown_guests_and_reports_the_count(mocker, capsys):
    queue_rows = [
        {"id": "instagram:a", "source": "instagram"},
        {"id": "partiful:quiet", "source": "partiful"},
        {"id": "partiful:tied", "source": "partiful"},
    ]

    def sql(query):
        if query == cli.QUEUE_QUERY:
            return queue_rows
        if "FROM people_sync_records" in query and "raw" in query:
            return [_row("partiful:quiet"), _row("partiful:tied", handles=("pal",))]
        if "FROM person_accounts" in query:
            return [{"handle": "pal"}]
        return []

    mocker.patch("people_sync.somadata.sql", side_effect=sql)
    cli.main(["queue"])
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert [r["id"] for r in out] == ["instagram:a", "partiful:tied"]
    assert out[1]["ties"] == ["Instagram @pal is on a person in People"]
    assert json.loads(captured.err) == {"quiet_guests": 1, "unknown_hidden": 0}
    cli.main(["queue", "--min-shared-events", "1"])
    assert [r["id"] for r in json.loads(capsys.readouterr().out)] == [
        "instagram:a",
        "partiful:quiet",
        "partiful:tied",
    ]


def test_reconcile_unknown_records_the_fingerprint_and_never_ignores(mocker, capsys):
    record = _row("partiful:u1", events=("e1", "e2"), handles=("pal",))
    queries, inserts = [], []

    def sql(query):
        queries.append(query)
        if "FROM people_sync_records" in query and "partiful:u1" in query:
            return [record]
        return []

    mocker.patch("people_sync.somadata.sql", side_effect=sql)
    mocker.patch("people_sync.somadata.insert", side_effect=lambda t, r: inserts.append((t, r)))
    reconcile.main(["unknown", "partiful:u1", "--apply"])
    assert not [q for q in queries if q.startswith("UPDATE")]
    ((table, rows),) = inserts
    assert table == "provenance"
    edge = rows[0]
    assert (edge["from_kind"], edge["rel"], edge["to_kind"], edge["to_ref"]) == (
        "manual", "mentions", "people_sync_records", "partiful:u1"
    )  # fmt: skip
    detail = json.loads(edge["detail"])
    assert detail["decision"] == "unknown"
    assert detail["fingerprint"] == {
        "events": ["e1", "e2"],
        "handles": ["pal"],
        "ties": [],
    }


def test_reconcile_unknown_dry_run_writes_nothing_and_refuses_non_pending(mocker, capsys):
    insert = mocker.patch("people_sync.somadata.insert")
    mocker.patch(
        "people_sync.somadata.sql",
        side_effect=lambda q: (
            [{**_row("partiful:m"), "status": "matched"}]
            if "partiful:m" in q
            else (
                [_row("partiful:u1")] if "partiful:u1" in q and "people_sync_records" in q else []
            )
        ),
    )
    reconcile.main(["unknown", "partiful:u1", "partiful:m"])
    insert.assert_not_called()
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and "partiful:m is matched" in out


def test_latest_unknown_wins(mocker):
    old = {
        "decision": "unknown",
        "record_id": "r",
        "answered_at": "2026-01-01",
        "fingerprint": {"events": ["a"]},
    }
    new = {**old, "answered_at": "2026-02-01", "fingerprint": {"events": ["a", "b"]}}
    mocker.patch(
        "people_sync.somadata.sql",
        return_value=[{"to_ref": "r", "detail": json.dumps(d)} for d in (new, old)],
    )
    assert triage.load_unknowns() == {"r": {"events": ["a", "b"]}}


@pytest.mark.parametrize("bad", ["not json", None])
def test_unreadable_unknown_detail_is_skipped(mocker, bad):
    mocker.patch("people_sync.somadata.sql", return_value=[{"to_ref": "r", "detail": bad}])
    assert triage.load_unknowns() == {}
