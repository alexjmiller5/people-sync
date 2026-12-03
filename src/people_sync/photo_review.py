"""Read-only Google contact-photo review with explicitly accepted local baselines."""

import fcntl
import hashlib
import json
import os
import tempfile
from collections import Counter
from pathlib import Path

from people_sync import photos, push, somadata


def _bindings(people):
    rows = somadata.sql(push.PEOPLE_SQL)
    counts = Counter(row["google_id"] for row in rows)
    bindings = {
        row["google_id"]: {
            "person": row["id"],
            "selected": row["contact_photo_id"],
            "selected_digest": row["photo_sha"],
        }
        for row in rows
        if row["id"] in people
    }
    if {row["person"] for row in bindings.values()} != set(people):
        raise ValueError("every selected person must have a linked Google contact")
    if len(bindings) > 10 or any(counts[resource] != 1 for resource in bindings):
        raise ValueError("select up to ten unambiguous Google contact bindings")
    return bindings


def _observe(resource, contact):
    if not isinstance(contact, dict) or contact.get("resourceName") != resource:
        return "unreadable", None
    url = push.google_photo(contact)
    if url:
        content = photos.fetch_url_photo(url)
        return ("custom", hashlib.sha256(content).hexdigest()) if content else ("unreadable", None)
    if push.port.own_photo(contact):
        return "unreadable", None
    if any(photo.get("default") for photo in contact.get("photos") or []):
        return "default", None
    return "missing", None


def _read(path):
    if not path.exists():
        return {}
    state = json.loads(path.read_text())
    if not isinstance(state, dict):
        raise ValueError("invalid photo review state")
    return state


def _report(bindings, state):
    records = push.read(list(bindings), fields="photos")
    result = []
    for resource, binding in sorted(bindings.items()):
        kind, digest = _observe(resource, records.get(resource))
        current = {"binding": binding, "kind": kind, "digest": digest}
        previous = state.get(resource)
        if not previous or previous.get("binding") != binding:
            previous = None
        if kind != "custom":
            status = kind
        elif not previous:
            status = "first-look"
        else:
            status = "unchanged" if previous == current else "changed"
        result.append(
            {"resource": resource, "previous": previous, "current": current, "status": status}
        )
    return result


def _save(path, state):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            json.dump(state, out)
            out.flush()
            os.fsync(out.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _accept(path, people, preview):
    if (
        not isinstance(preview, list)
        or not preview
        or any(not isinstance(row, dict) for row in preview)
    ):
        raise ValueError("expected a photo review preview")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _read(path)
        bindings = _bindings(people)
        current = _report(bindings, state)
        if any(row["status"] == "unreadable" for row in current):
            raise ValueError("unreadable Google photo, review state was kept")
        if (
            len(preview) != len(current)
            or any(
                old.get("resource") != new["resource"]
                or old.get("current") != new["current"]
                or new["previous"] not in (old.get("previous"), new["current"])
                for old, new in zip(preview, current, strict=True)
            )
            or _bindings(people) != bindings
        ):
            raise ValueError("stale photo review, run a fresh preview")
        updated = state | {row["resource"]: row["current"] for row in current}
        if updated != state:
            _save(path, updated)
        return current


def run(args):
    if len(args.person) > 10:
        raise SystemExit("select up to ten people")
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = root / "people-sync" / "google-photo-review.json"
    try:
        if args.accept:
            report = _accept(path, args.person, json.loads(args.accept.read_text()))
        else:
            report = _report(_bindings(args.person), _read(path))
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(report, indent=2))
