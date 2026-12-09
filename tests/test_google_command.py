import subprocess

import pytest

from people_sync import google, google_cleanup, photos, port, sources


@pytest.mark.parametrize(
    ("invoke", "response", "arguments"),
    [
        (sources.collect_google, '{"contacts":[]}', ["contacts", "list"]),
        (google_cleanup.user_groups, "{}", ["api", "call"]),
        (lambda: photos.fetch_google_photo("people/c1"), "{}", ["contacts", "raw"]),
        (lambda: port._gog(["contacts", "raw", "people/c1"], "{}"), "{}", ["contacts", "raw"]),
    ],
)
def test_google_call_uses_only_the_configured_command(
    monkeypatch, mocker, invoke, response, arguments
):
    monkeypatch.setenv(
        "PEOPLE_SYNC_GOOGLE_COMMAND", '["/path with spaces/gog", "--client=fixture"]'
    )
    monkeypatch.setenv("GOG_ACCESS_TOKEN", "unrelated-session")
    run = mocker.patch(
        "subprocess.run", return_value=subprocess.CompletedProcess([], 0, response, "")
    )

    invoke()

    (argv,), kwargs = run.call_args
    assert argv[:4] == ["/path with spaces/gog", "--client=fixture", *arguments]
    assert "GOG_ACCESS_TOKEN" not in kwargs["env"]


@pytest.mark.parametrize("setting", [None, "", "[]", '"gog"', '["gog", 1]', '[" "]'])
def test_google_ingest_refuses_to_fall_back_to_path(monkeypatch, mocker, setting):
    if setting is None:
        monkeypatch.delenv("PEOPLE_SYNC_GOOGLE_COMMAND", raising=False)
    else:
        monkeypatch.setenv("PEOPLE_SYNC_GOOGLE_COMMAND", setting)
    run = mocker.patch(
        "subprocess.run",
        return_value=subprocess.CompletedProcess([], 0, '{"contacts":[]}', ""),
    )

    with pytest.raises(google.ConfigurationError, match="PEOPLE_SYNC_GOOGLE_COMMAND"):
        sources.collect_google()

    run.assert_not_called()
