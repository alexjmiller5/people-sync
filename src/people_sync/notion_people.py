"""New person ids, with Notion as an optional anchor.

When a Notion People data source is configured, a new person's soma id
IS their Notion page id (dash-stripped): that keeps Notion-side relations
(gifts, quotes, trips) resolvable. Without one, the id is minted locally in
the same 32-hex shape and Notion is never contacted.
"""

import os
import uuid

import httpx

from people_sync import notion_settings

DATA_SOURCE_ENV = "PEOPLE_SYNC_NOTION_PEOPLE_DS"
MISSING_DS_MSG = f"Set people_data_source in notion.json or {DATA_SOURCE_ENV}"
_API = "https://api.notion.com/v1/pages"
MISSING_TOKEN_MSG = "NOTION_API_TOKEN is not set - cannot create a Notion People stub page"


def people_data_source() -> str | None:
    if DATA_SOURCE_ENV in os.environ:
        return os.environ[DATA_SOURCE_ENV] or None
    data_source = notion_settings.read().get("people_data_source")
    if data_source is not None and not isinstance(data_source, str):
        raise ValueError("people_data_source in notion.json must be a string")
    return data_source or None


def create_stub(name: str) -> str:
    data_source = people_data_source()
    if not data_source:
        raise RuntimeError(MISSING_DS_MSG)
    token = os.environ.get("NOTION_API_TOKEN")
    if not token:
        raise RuntimeError(MISSING_TOKEN_MSG)
    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": "2026-03-11",
        "Content-Type": "application/json",
    }
    body = {
        "parent": {"type": "data_source_id", "data_source_id": data_source},
        "properties": {"title": {"title": [{"text": {"content": name}}]}},
    }
    resp = httpx.post(_API, headers=headers, json=body, timeout=30)
    resp.raise_for_status()
    return resp.json()["id"]


def new_person_id(name: str) -> tuple[str, str | None]:
    """(soma person id, Notion page id or None). Notion only when configured."""
    if not people_data_source():
        return uuid.uuid4().hex, None
    page_id = create_stub(name)
    return page_id.replace("-", ""), page_id
