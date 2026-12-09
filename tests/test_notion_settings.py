import json

import httpx
import pytest

from people_sync import notion_people, reconcile


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv(notion_people.DATA_SOURCE_ENV, raising=False)
    monkeypatch.delenv(reconcile.RELATIONS_ENV, raising=False)
    path = tmp_path / "people-sync" / "notion.json"
    path.parent.mkdir()
    return path


def test_configured_mirror_supplies_stub_and_relation_queries(settings, monkeypatch, mocker):
    settings.write_text(
        json.dumps(
            {
                "people_data_source": "fixture-people",
                "relations": {"Fixtures": ["fixture-related", "fixture-property"]},
            }
        )
    )
    monkeypatch.setenv("NOTION_API_TOKEN", "fixture-token")
    response = httpx.Response(
        200, json={"id": "aaaa-bbbb"}, request=httpx.Request("POST", "https://example.invalid/")
    )
    post = mocker.patch("people_sync.notion_people.httpx.post", return_value=response)
    assert notion_people.new_person_id("Fixture Person") == ("aaaabbbb", "aaaa-bbbb")
    assert post.call_args.kwargs["json"]["parent"]["data_source_id"] == "fixture-people"
    mocker.stop(post)
    self_relations = mocker.patch("people_sync.reconcile._one_way_self_relations", return_value={})
    mocker.patch("people_sync.reconcile._own_relations", return_value={})
    query = mocker.patch(
        "people_sync.reconcile.httpx.post",
        return_value=httpx.Response(
            200,
            json={"results": [], "has_more": False},
            request=httpx.Request("POST", "https://example.invalid/"),
        ),
    )

    assert reconcile.notion_relations() == {"Fixtures": ("fixture-related", "fixture-property")}
    reconcile.report_notion_relations("aaaa-bbbb")
    self_relations.assert_called_once_with("fixture-people", "fixture-token")
    assert "fixture-related" in query.call_args.args[0]


def test_environment_can_disable_configured_mirror(settings, monkeypatch, mocker):
    settings.write_text(
        '{"people_data_source":"fixture-people","relations":{"Fixtures":["ds","p"]}}'
    )
    monkeypatch.setenv(notion_people.DATA_SOURCE_ENV, "")
    monkeypatch.setenv(reconcile.RELATIONS_ENV, "")
    post = mocker.patch("people_sync.notion_people.httpx.post")

    assert notion_people.new_person_id("Fixture Person")[1] is None
    assert reconcile.notion_relations() == {}
    post.assert_not_called()


def test_invalid_settings_are_rejected_before_creating_stub(settings, mocker):
    settings.write_text('{"people_data_source": []}')
    post = mocker.patch("people_sync.notion_people.httpx.post")

    with pytest.raises(ValueError, match="people_data_source"):
        notion_people.new_person_id("Fixture Person")
    post.assert_not_called()
