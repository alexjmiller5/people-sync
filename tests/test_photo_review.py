import json

import pytest

from people_sync import cli, photos, push


def test_google_photo_review_through_cli(monkeypatch, tmp_path, capsys):
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    resource = "people/c1"
    row = {"id": "p1", "google_id": resource, "contact_photo_id": "ph1", "photo_sha": "soma"}
    photo = {"url": "https://example.test/photo", "metadata": {"source": {"type": "CONTACT"}}}
    remote = {"resourceName": resource, "photos": [photo]}
    content = [b"photo-a"]
    monkeypatch.setattr(push.somadata, "sql", lambda query: [row.copy()])
    monkeypatch.setattr(push, "read", lambda resources, **kw: {resource: remote})
    monkeypatch.setattr(photos, "fetch_url_photo", lambda url: content[0])

    def preview():
        cli.main(["photos", "review", "--person", "p1"])
        return json.loads(capsys.readouterr().out)

    path = tmp_path / "decision.json"

    def accept(preview):
        path.write_text(json.dumps(preview))
        cli.main(["photos", "review", "--person", "p1", "--accept", str(path)])
        capsys.readouterr()

    first = preview()
    assert first[0]["status"] == "first-look"
    assert not state.exists()
    accept(first)
    assert preview()[0]["status"] == "unchanged"
    accept(first)

    content[0] = b"photo-b"
    changed = preview()
    assert changed[0]["status"] == "changed"
    content[0] = b"photo-c"
    with pytest.raises(SystemExit, match="stale"):
        accept(changed)
    content[0] = b"photo-b"
    row["contact_photo_id"] = "ph2"
    with pytest.raises(SystemExit, match="stale"):
        accept(changed)
    assert preview()[0]["status"] == "first-look"

    row["contact_photo_id"] = "ph1"
    content[0] = None
    unavailable = preview()
    assert unavailable[0]["status"] == "unreadable"
    with pytest.raises(SystemExit, match="unreadable"):
        accept(unavailable)
    remote["photos"] = [{"default": True}]
    assert preview()[0]["status"] == "default"
    remote["photos"] = []
    assert preview()[0]["status"] == "missing"

    content[0] = b"photo-a"
    remote["photos"] = [photo]
    assert preview()[0]["status"] == "unchanged"
    row["id"] = "p2"
    with pytest.raises(SystemExit, match="linked"):
        preview()
