"""Fictional preferred-name decisions; no address-book access."""

import pytest

from people_sync import contact, port, reconcile


PERSON = {
    "id": "fictional-1",
    "name": "Example Middle Family",
    "first_name": "Example",
    "middle_name": "Middle",
    "last_name": "Family",
    "nickname": "Éx",
}


def test_unreviewed_alias_is_held():
    with pytest.raises(ValueError, match="nickname needs review"):
        contact.soma_state(PERSON, [], [], [])


def test_reviewed_preference_exports_without_changing_canonical_identity():
    p = PERSON | {"nickname_export": True}
    state = contact.soma_state(p, [], [], [])
    assert state["names"]["given"] == "Example"
    assert contact.to_google(state)["names"] == [{"givenName": "Éx", "familyName": "Family"}]
    assert port.name_parts(p, [])[0] == contact.to_google(state)["names"][0]
    g = contact.google_state({"names": contact.to_google(state)["names"]})
    assert contact.diff(state, g, "changed") == []
    g["names"]["family"] = "Changed"
    (item,) = contact.diff(state, g, "changed")
    assert item["kind"] == "conflict"
    assert item["google"]["given"] == "Example"


def test_middle_name_stays_in_soma_and_out_of_google():
    p = PERSON | {"nickname": None}
    state = contact.soma_state(p, [], [], [])
    exported = contact.to_google(state)["names"]
    assert exported == [{"givenName": "Example", "familyName": "Family"}]
    assert port.name_parts(p, []) == (exported[0], [])
    assert state["names"]["middle"] == "Middle"
    g = contact.google_state({"names": exported})
    assert contact.diff(state, g, "changed") == []
    # accepting a family-name edit made in Google must not drop the middle name from soma
    g["names"]["family"] = "Changed"
    (item,) = contact.diff(state, g, "changed")
    writes = contact.Writes()
    writes.take(p["id"], "people/c1", item, "2026-01-01")
    assert writes.people[p["id"]]["name"] == "Example Middle Changed"


def test_reviewed_alias_keeps_official_name():
    state = contact.soma_state(PERSON | {"nickname_export": False}, [], [], [])
    assert contact.to_google(state)["names"][0]["givenName"] == "Example"


def test_rename_never_populates_preferred_nickname():
    updates = {}
    notes = reconcile._rename(PERSON | {"nickname": None}, "Another Family", updates, None)
    assert "nickname" not in updates
    assert "aka: Example Middle Family" in notes


def test_decision_is_bound_to_current_exact_value(tmp_path):
    from people_sync import nicknames
    import json

    path = tmp_path / "decisions.json"
    path.write_text(json.dumps({PERSON["id"]: {"nickname": "Éx", "use": True}}))
    assert nicknames.review([PERSON], path)[0]["nickname_export"] is True
    with pytest.raises(ValueError, match="nickname needs review"):
        nicknames.review([PERSON | {"nickname": "Changed"}], path)
    with pytest.raises(ValueError, match="nickname needs review"):
        nicknames.review([PERSON], tmp_path / "missing.json")


def test_duplicate_decisions_reject_instead_of_selecting_last(tmp_path):
    from people_sync import nicknames

    path = tmp_path / "duplicates.json"
    path.write_text(
        '{"fictional-1":{"nickname":"Éx","use":false},"fictional-1":{"nickname":"Éx","use":true}}'
    )
    with pytest.raises(ValueError, match="duplicate nickname decision"):
        nicknames.review([PERSON], path)


@pytest.mark.parametrize("value", [None, "", "  "])
def test_blank_nickname_preserves_existing_name_fallback(value):
    p = PERSON | {"nickname": value}
    assert (
        contact.to_google(contact.soma_state(p, [], [], []))["names"][0]["givenName"] == "Example"
    )
