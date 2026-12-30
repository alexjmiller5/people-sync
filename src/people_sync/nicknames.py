"""Reviewed preferred names, separate from legacy merge aliases."""

import json
import os
from pathlib import Path


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate nickname decision")
        result[key] = value
    return result


def review(rows: list[dict], path: str | Path | None = None) -> list[dict]:
    path = (
        Path(path)
        if path
        else Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        / "people-sync"
        / "nicknames.json"
    )
    decisions = json.loads(path.read_text(), object_pairs_hook=_unique) if path.exists() else {}
    if not isinstance(decisions, dict):
        raise ValueError("nickname decisions must be an object")
    result = []
    for row in rows:
        row = row.copy()
        value = row.get("nickname")
        if value and value.strip():
            decision = decisions.get(row["id"])
            if (
                not isinstance(decision, dict)
                or decision.get("nickname") != value
                or type(decision.get("use")) is not bool
            ):
                raise ValueError("nickname needs review: " + row["id"])
            row["nickname_export"] = decision["use"]
        result.append(row)
    return result


def exception(person: dict) -> dict | None:
    """`people.google_contacts_name`, the rare whole-name exception: first word given, rest family."""
    first, _, rest = " ".join((person.get("google_contacts_name") or "").split()).partition(" ")
    return {"given": first, "middle": None, "family": rest or None} if first else None


def given(person: dict, fallback):
    value = person.get("nickname")
    if not value or not value.strip():
        return fallback
    if type(person.get("nickname_export")) is not bool:
        raise ValueError("nickname needs review: " + person["id"])
    return value if person["nickname_export"] else fallback
