"""Quiet Partiful triage: which pending guests are worth asking about.

A Partiful guest is anyone who shared an event, so on its own a pending
record is noise. One surfaces in `queue` only with a tie to the user: at
least `min_events` shared events (default 2), or an Instagram handle that a
People person already holds or that is in the user's Instagram records.
(Partiful records carry no phone number, so there is no phone tie.) The
rest stay pending and are only counted.

A "don't know" answer (`reconcile unknown`) is a `mentions` edge from a manual
source to the record carrying the evidence fingerprint at the time (event
ids, handles, ties). The record stays hidden while the fingerprint is the
same and resurfaces, with what changed, when it is not. Status never changes.
"""

import hashlib
import json
import os

from people_sync import somadata
from people_sync.match import letters

MIN_SHARED_EVENTS = 2


def _raw(row: dict) -> dict:
    try:
        raw = json.loads(row.get("raw") or "{}")
    except json.JSONDecodeError:
        return {}
    return raw if isinstance(raw, dict) else {}


def _events(raw: dict) -> dict[str, str]:
    return {e["id"]: e.get("title") or e["id"] for e in raw.get("events") or [] if e.get("id")}


def _handles(raw: dict) -> list[str]:
    return sorted({h.lower() for h in raw.get("instagram_handles") or [] if h})


def ties(raw: dict, held: set[str], followed: set[str], min_events: int) -> list[str]:
    """Human-readable ties; `held`/`followed` are Instagram handle letters on People
    persons / in the user's Instagram ledger records."""
    out = []
    n = len(_events(raw))
    if n >= min_events:
        out.append(f"shares {n} events with you")
    for h in _handles(raw):
        if letters(h) in held:
            out.append(f"Instagram @{h} is on a person in People")
        elif letters(h) in followed:
            out.append(f"Instagram @{h} is in your Instagram records")
    return out


def fingerprint(raw: dict, tie_list: list[str]) -> dict:
    """Event ids, handles and handle ties; the event-count tie is left out, since the
    events are already here and the count threshold is a queue option."""
    handle_ties = sorted(t for t in tie_list if not t.startswith("shares "))
    return {"events": sorted(_events(raw)), "handles": _handles(raw), "ties": handle_ties}


def changes(old: dict, new: dict, titles: dict[str, str]) -> list[str]:
    out = [
        f"new shared event: {titles.get(e, e)}"
        for e in new["events"]
        if e not in old.get("events", [])
    ]
    out += [
        f"new Instagram handle: @{h}" for h in new["handles"] if h not in old.get("handles", [])
    ]
    out += [f"new tie: {t}" for t in new["ties"] if t not in old.get("ties", [])]
    return out or ["evidence changed"]


def screen(
    rows: list[dict],
    held: set[str],
    followed: set[str],
    unknowns: dict[str, dict],
    min_events: int = MIN_SHARED_EVENTS,
) -> tuple[dict[str, dict], dict[str, int]]:
    """Pending Partiful rows -> ({record id: {ties, resurfaced?}} to surface, counts)."""
    surfaced, counts = {}, {"quiet_guests": 0, "unknown_hidden": 0}
    for row in rows:
        raw = _raw(row)
        found = ties(raw, held, followed, min_events)
        if not found:
            counts["quiet_guests"] += 1
            continue
        entry: dict = {"ties": found}
        prior = unknowns.get(row["id"])
        if prior is not None:
            now = fingerprint(raw, found)
            if now == prior:
                counts["unknown_hidden"] += 1
                continue
            entry["resurfaced"] = changes(prior, now, _events(raw))
        surfaced[row["id"]] = entry
    return surfaced, counts


def load_handles() -> tuple[set[str], set[str]]:
    held = {
        letters(a["handle"])
        for a in somadata.sql(
            "SELECT handle FROM person_accounts WHERE deleted_at IS NULL "
            "AND platform = 'instagram' AND handle IS NOT NULL"
        )
    }
    followed = {
        letters(r["handle"])
        for r in somadata.sql(
            "SELECT handle FROM people_sync_records WHERE source = 'instagram' "
            "AND deleted_at IS NULL AND handle IS NOT NULL"
        )
    }
    return held - {""}, followed - {""}


def load_unknowns() -> dict[str, dict]:
    """The latest don't-know fingerprint per record."""
    latest: dict[str, dict] = {}
    for row in somadata.sql(
        "SELECT to_ref, detail FROM provenance WHERE from_kind = 'manual' AND rel = 'mentions' "
        "AND to_kind = 'people_sync_records' AND deleted_at IS NULL"
    ):
        try:
            d = json.loads(row.get("detail") or "")
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(d, dict) or d.get("decision") != "unknown":
            continue
        rid = row["to_ref"]
        if rid not in latest or d.get("answered_at", "") > latest[rid].get("answered_at", ""):
            latest[rid] = d
    return {rid: d.get("fingerprint") or {} for rid, d in latest.items()}


def queue(rows: list[dict], min_events: int = MIN_SHARED_EVENTS) -> tuple[list[dict], dict]:
    """Filter `cli.QUEUE_QUERY` rows: non-Partiful rows pass untouched."""
    ids = [r["id"] for r in rows if r.get("source") == "partiful"]
    if not ids:
        return rows, {"quiet_guests": 0, "unknown_hidden": 0}
    pending = []
    for start in range(0, len(ids), 200):
        chunk = ", ".join(somadata.sq(i) for i in ids[start : start + 200])
        pending += somadata.sql(f"SELECT id, raw FROM people_sync_records WHERE id IN ({chunk})")
    surfaced, counts = screen(pending, *load_handles(), load_unknowns(), min_events)
    out = [
        {**r, **surfaced[r["id"]]} if r["id"] in surfaced else r
        for r in rows
        if r.get("source") != "partiful" or r["id"] in surfaced
    ]
    return out, counts


def unknown_edge(record: dict, held: set[str], followed: set[str]) -> dict:
    raw = _raw(record)
    fp = fingerprint(raw, ties(raw, held, followed, MIN_SHARED_EVENTS))
    detail = {
        "decision": "unknown",
        "record_id": record["id"],
        "fingerprint": fp,
        "answered_at": somadata.now_iso(),
        "context": "The owner did not know who this is; ask again when the evidence changes.",
        "confidence": "low",
    }
    digest = hashlib.sha256(json.dumps([record["id"], fp]).encode()).hexdigest()
    return {
        "id": f"unknown:{digest}",
        "from_kind": "manual",
        "from_ref": None,
        "to_kind": "people_sync_records",
        "to_ref": record["id"],
        "field": None,
        "rel": "mentions",
        "detail": json.dumps(detail),
        "asserted_by": os.environ.get("PEOPLE_SYNC_ASSERTED_BY")
        or "script:people-sync reconcile unknown",
    }
