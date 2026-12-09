import json

import pytest

from people_sync import sources


@pytest.fixture(autouse=True)
def retained_service(monkeypatch, tmp_path):
    from people_sync import photos

    stored = {}
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(photos, "put_object", lambda k, b, **kw: stored.__setitem__(k, b))
    monkeypatch.setattr(photos, "get_object", stored.__getitem__)


GOOGLE_LIST_PAGE1 = json.dumps(
    {
        "contacts": [
            {"resource": "people/c1", "name": "Test Person", "birthday": "2000-01-01"},
            {"resource": "people/c2", "name": "Bare Person"},
            {"resource": "people/c3", "name": "Broken Person"},
        ],
        "nextPageToken": "tok1",
    }
)
GOOGLE_LIST_PAGE2 = json.dumps(
    {"contacts": [{"resource": "people/c4", "name": "Last Page Person"}]}
)

GOOGLE_RAW_C1 = json.dumps(
    {
        "resourceName": "people/c1",
        "names": [{"displayName": "Test Person", "metadata": {"primary": True}}],
        "memberships": [
            {"contactGroupMembership": {"contactGroupResourceName": "contactGroups/myContacts"}}
        ],
        "organizations": [{"name": "Test Org"}],
        "birthdays": [{"text": "2000-01-01"}],
        "photos": [{"url": "https://example.com/c1.jpg", "metadata": {"primary": True}}],
        "emailAddresses": [{"value": "synthetic@example.com"}],
        "phoneNumbers": [{"value": "+1 (555) 010-0000"}],
    }
)
GOOGLE_RAW_C2 = json.dumps(
    {
        "resourceName": "people/c2",
        "names": [{"displayName": "Bare Person"}],
    }
)
GOOGLE_RAW_C4 = json.dumps(
    {
        "resourceName": "people/c4",
        "names": [{"displayName": "Last Page Person"}],
    }
)


def _fake_run_google(cmd, **kwargs):
    class Proc:
        def __init__(self, stdout, returncode=0):
            self.stdout = stdout
            self.returncode = returncode
            self.stderr = ""

    if cmd[:3] == ["gog", "contacts", "list"]:
        if "--page" in cmd:
            return Proc(GOOGLE_LIST_PAGE2)
        return Proc(GOOGLE_LIST_PAGE1)
    if cmd[:3] == ["gog", "contacts", "raw"]:
        rid = cmd[3]
        if rid == "people/c1":
            return Proc(GOOGLE_RAW_C1)
        if rid == "people/c2":
            return Proc(GOOGLE_RAW_C2)
        if rid == "people/c3":
            return Proc("not json", returncode=0)
        if rid == "people/c4":
            return Proc(GOOGLE_RAW_C4)
    raise AssertionError(f"unexpected command {cmd}")


def test_fetch_google_maps_full_contact(mocker, monkeypatch):
    monkeypatch.setenv("PEOPLE_SYNC_GOOGLE_COMMAND", '["gog"]')
    mocker.patch("people_sync.sources.subprocess.run", side_effect=_fake_run_google)
    recs = {r.source_id: r for r in sources.fetch_google()[0]}

    full = recs["people/c1"]
    assert full.source == "google_contacts"
    assert full.name == "Test Person"
    assert full.handle is None
    assert full.follows_me is None and full.i_follow is None
    assert full.raw["labels"] == [
        {"contactGroupMembership": {"contactGroupResourceName": "contactGroups/myContacts"}}
    ]
    assert full.raw["org"] == [{"name": "Test Org"}]
    assert full.raw["photo_url"] == "https://example.com/c1.jpg"
    # phone/email never copied into raw - same boundary as Apple
    assert "emailAddresses" not in full.raw
    assert "phoneNumbers" not in full.raw


def test_fetch_google_paginates_and_skips_malformed(mocker, monkeypatch):
    monkeypatch.setenv("PEOPLE_SYNC_GOOGLE_COMMAND", '["gog"]')
    mocker.patch("people_sync.sources.subprocess.run", side_effect=_fake_run_google)
    recs = {r.source_id: r for r in sources.fetch_google()[0]}

    # people/c3's raw call returns invalid JSON - must be skipped, not crash
    assert "people/c3" not in recs
    # bare contact still produces a record with empty label/org lists
    bare = recs["people/c2"]
    assert bare.raw["labels"] == []
    assert bare.raw["org"] == []
    assert bare.raw["photo_url"] is None
    # second page (via nextPageToken) was fetched
    assert "people/c4" in recs
    assert len(recs) == 3  # c1, c2, c4 (c3 skipped)


def test_fetch_google_skips_list_entry_missing_resource(mocker, monkeypatch):
    monkeypatch.setenv("PEOPLE_SYNC_GOOGLE_COMMAND", '["gog"]')

    def fake_run(cmd, **kwargs):
        class Proc:
            def __init__(self, stdout, returncode=0):
                self.stdout = stdout
                self.returncode = returncode
                self.stderr = ""

        if cmd[:3] == ["gog", "contacts", "list"]:
            return Proc(
                json.dumps(
                    {
                        "contacts": [
                            {"name": "No Resource Person"},  # missing "resource" entirely
                            {"resource": "people/c9", "name": "Good Person"},
                        ]
                    }
                )
            )
        if cmd[:3] == ["gog", "contacts", "raw"]:
            return Proc(
                json.dumps({"resourceName": "people/c9", "names": [{"displayName": "Good Person"}]})
            )
        raise AssertionError(f"unexpected command {cmd}")

    mocker.patch("people_sync.sources.subprocess.run", side_effect=fake_run)
    log = mocker.patch("people_sync.sources.log")

    recs, complete = sources.fetch_google()

    # the entry missing "resource" never reaches a raw call or a Record
    assert [r.source_id for r in recs] == ["people/c9"]
    assert complete is False  # a skipped entry means the inventory is not whole
    log.warning.assert_any_call(
        "skipping malformed entry",
        source="google_contacts",
        index=0,
        reason="missing resource",
    )


APPLE_ROWS_DB1 = json.dumps(
    [
        {
            "id": "AAAA1111-0000-0000-0000-000000000000:ABPerson",
            "first": "Test",
            "last": "Person",
            "middle": None,
            "nick": None,
            "org": "Test Org",
            "title": None,
            "birthday_epoch": -31622400,
            "birthday_offset_seconds": 0,
            "phone_count": 2,
            "email_count": 0,
        },
        {
            "id": None,
            "first": None,
            "last": None,
            "middle": None,
            "nick": None,
            "org": "Orphan Org",
            "title": None,
            "birthday_epoch": None,
            "birthday_offset_seconds": None,
            "phone_count": 0,
            "email_count": 0,
        },
    ]
)
APPLE_ROWS_DB2 = json.dumps(
    [
        {
            "id": "BBBB2222-0000-0000-0000-000000000000:ABPerson",
            "first": None,
            "last": None,
            "middle": None,
            "nick": "Nicky",
            "org": None,
            "title": None,
            "birthday_epoch": None,
            "birthday_offset_seconds": None,
            "phone_count": 0,
            "email_count": 1,
        }
    ]
)


def _fake_run_apple(cmd, **kwargs):
    class Proc:
        def __init__(self, stdout, returncode=0):
            self.stdout = stdout
            self.returncode = returncode
            self.stderr = ""

    assert cmd[0] == "sqlite3"
    db_arg = cmd[2]
    if "db1" in db_arg:
        return Proc(APPLE_ROWS_DB1)
    if "db2" in db_arg:
        return Proc(APPLE_ROWS_DB2)
    raise AssertionError(f"unexpected command {cmd}")


def test_fetch_apple_maps_and_skips_missing_id(mocker):
    mocker.patch(
        "people_sync.sources._db_paths", return_value=["/fake/db1.abcddb", "/fake/db2.abcddb"]
    )
    mocker.patch("people_sync.sources.subprocess.run", side_effect=_fake_run_apple)

    recs = {r.source_id: r for r in sources.fetch_apple()[0]}

    # the row with id=None is skipped, not crashed on
    assert len(recs) == 2

    full = recs["AAAA1111-0000-0000-0000-000000000000:ABPerson"]
    assert full.source == "apple_contacts"
    assert full.handle is None
    assert full.name == "Test Person"
    assert full.raw["org"] == "Test Org"
    assert full.raw["birthday"] == "2000-01-01"
    assert full.raw["has_phone"] is True
    assert full.raw["has_email"] is False
    # hard privacy rule: no actual phone/email values ever appear
    assert not any(
        k
        for k in full.raw
        if k
        not in {
            "first",
            "last",
            "middle",
            "nick",
            "org",
            "title",
            "birthday",
            "has_phone",
            "has_email",
        }
    )

    nick = recs["BBBB2222-0000-0000-0000-000000000000:ABPerson"]
    assert nick.name == "Nicky"  # falls back to nickname when no first/last
    assert nick.raw["has_phone"] is False
    assert nick.raw["has_email"] is True


def test_fetch_apple_no_databases_found(mocker):
    mocker.patch("people_sync.sources._db_paths", return_value=[])
    run = mocker.patch("people_sync.sources.subprocess.run")
    assert sources.fetch_apple() == ([], False)  # no inventory: never reads as complete
    run.assert_not_called()


def test_phone_index_and_google_contact_ids(mocker):
    from people_sync import sources

    rows = [
        {
            "id": "11111111-1111-1111-1111-111111111111:ABPerson",
            "external": "abc123",
            "number": "+1 (555) 000-1111",
        },
        {
            "id": "22222222-2222-2222-2222-222222222222:ABPerson",
            "external": None,
            "number": "555-0002222",
        },
        {"id": None, "external": None, "number": "1"},
    ]
    mocker.patch.object(sources, "_db_paths", return_value=["/tmp/x.abcddb"])
    mocker.patch.object(sources, "_run", return_value=json.dumps(rows))
    index = sources.phone_index()
    assert index == {
        "5550001111": [{"apple": rows[0]["id"], "external": "abc123", "number": "15550001111"}],
        "5550002222": [{"apple": rows[1]["id"], "external": None, "number": "5550002222"}],
    }
    mocker.patch.object(
        sources.somadata,
        "sql",
        return_value=[
            {
                "id": "google_contacts:people/c9",
                "raw": json.dumps(
                    {"names": [{"metadata": {"source": {"type": "CONTACT", "id": "abc123"}}}]}
                ),
            }
        ],
    )
    assert sources.google_contact_ids() == {"abc123": "google_contacts:people/c9"}


def test_google_ingest_does_not_promote_a_default_photo_url(mocker, monkeypatch):
    monkeypatch.setenv("PEOPLE_SYNC_GOOGLE_COMMAND", '["gog"]')
    person = json.loads(GOOGLE_RAW_C1)
    person["photos"] = [{"url": "https://example.test/shadow.jpg", "default": True}]
    monkeypatch.setattr(
        __import__(__name__, fromlist=["GOOGLE_RAW_C1"]), "GOOGLE_RAW_C1", json.dumps(person)
    )
    mocker.patch("people_sync.sources.subprocess.run", side_effect=_fake_run_google)
    records, _ = sources.fetch_google()
    assert next(r for r in records if r.source_id == "people/c1").raw["photo_url"] is None
