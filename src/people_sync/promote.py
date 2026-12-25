"""Promote scraped profile facts onto the person they were matched to.

A profile row is a cache; a fact becomes estate data only here, and only
with a provenance edge (soma-map: no edge, no write). Conservative by
construction: fills empty values and adds rows, never overwrites or
closes anything - a conflict (a different birthday, a different current
city or employer) is reported for triage until `resolve` decides it. A more or less
specific form of a known value ("Boston, Massachusetts, United States" for
"Boston, Massachusetts") counts as known, and so do a city's LinkedIn metro name and
a state written out or abbreviated (`_city`). A bare country is not a city, and a LinkedIn
job needs a capture that classified it as a company.

Facts and where they go:
- location  -> person_locations (open row, city verbatim, source=platform)
- work[0]   -> person_employments (open row, company, source=platform)
- birthday  -> people.birthday (YYYY-MM-DD or --MM-DD, when empty) or
               people.slightly_known_birthday (--MM, when empty)
- avatar    -> person_photos (the scrape's R2 object, sha-deduped per person)

A birthday month that contradicts a known birthday is a conflict. Accounts a
matched person lists on Partiful (Instagram, Snapchat, LinkedIn) and the
estate lacks are reported under `accounts`, never written: linking one is
`reconcile link` with the user's word.

Dry-run by default; `--apply` writes. Every write is idempotent through
the deterministic provenance edge id.
"""

import json
import os
import re
from datetime import datetime
from dataclasses import dataclass, field

from people_sync import somadata
from people_sync.ledger import capture_edge_id

FROM_KIND = "people_sync_profiles"
PLATFORMS = (
    "facebook",
    "linkedin",
    "strava",
    "instagram",
    "partiful",
    "spotify",
    "venmo",
    "whatsapp",
)


@dataclass
class Op:
    kind: str  # location | employment | birthday | photo | conflict
    person_id: str
    record_id: str
    platform: str
    value: str
    detail: dict = field(default_factory=dict)
    raw_r2_key: str | None = None


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


STATES = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar", "california": "ca",
    "colorado": "co", "connecticut": "ct", "delaware": "de", "florida": "fl", "georgia": "ga",
    "hawaii": "hi", "idaho": "id", "illinois": "il", "indiana": "in", "iowa": "ia",
    "kansas": "ks", "kentucky": "ky", "louisiana": "la", "maine": "me", "maryland": "md",
    "massachusetts": "ma", "michigan": "mi", "minnesota": "mn", "mississippi": "ms",
    "missouri": "mo", "montana": "mt", "nebraska": "ne", "nevada": "nv", "new hampshire": "nh",
    "new jersey": "nj", "new mexico": "nm", "new york": "ny", "north carolina": "nc",
    "north dakota": "nd", "ohio": "oh", "oklahoma": "ok", "oregon": "or", "pennsylvania": "pa",
    "rhode island": "ri", "south carolina": "sc", "south dakota": "sd", "tennessee": "tn",
    "texas": "tx", "utah": "ut", "vermont": "vt", "virginia": "va", "washington": "wa",
    "west virginia": "wv", "wisconsin": "wi", "wyoming": "wy", "district of columbia": "dc",
    "d c": "dc",
}  # fmt: skip
_STATE_RE = re.compile(r"\b(" + "|".join(STATES) + r")\b")


def _city(s: str | None) -> str:
    """A city in one spelling: LinkedIn's metro forms ("Greater Boston", "New York City
    Metropolitan Area") name their city, ", United States" is dropped, and a state name
    is its abbreviation ("Washington, District of Columbia" = "Washington D.C.").
    Both sides go through this, so a city named like a state still compares equal."""
    v = re.sub(r" united states$", "", _norm(s))
    v = re.sub(r"^greater | metropolitan area$| area$", "", v)
    v = re.sub(r"^new york city\b", "new york", v)
    return _STATE_RE.sub(lambda m: STATES[m[1]], v)


def _known(value: str, known: set[str]) -> bool:
    """A normalized value is known when it equals a known one or one of them
    is a word-prefix of the other ("boston massachusetts" and "boston
    massachusetts united states"; "acme" and "acme labs")."""
    v = value + " "
    return any(v.startswith(k + " ") or (k + " ").startswith(v) for k in known)


def _month(value: str) -> str | None:
    """MM from YYYY-MM-DD, --MM-DD or --MM."""
    m = re.fullmatch(r"(?:\d{4}|-)-(\d{2})(?:-\d{2})?", value)
    return m.group(1) if m else None


def _asserted_by() -> str:
    return os.environ.get("PEOPLE_SYNC_ASSERTED_BY") or "script:people-sync promote"


def plan(
    profiles: list[dict],
    people: dict[str, dict],
    locations: list[dict],
    employments: list[dict],
    photos: list[dict],
    edges: set[str],
) -> list[Op]:
    """Pure: what would be written, given the current estate."""
    open_locs: dict[str, dict[str, str]] = {}  # person -> {_city form: stored spelling}
    open_ids: dict[tuple[str, str], list[str]] = {}  # (person, field) -> open row ids
    for row in locations:
        if row.get("end") is None:
            open_locs.setdefault(row["person_id"], {})[_city(row.get("city"))] = (
                row.get("city") or ""
            )
            open_ids.setdefault((row["person_id"], "city"), []).append(row.get("id"))
    open_jobs: dict[str, set[str]] = {}
    for row in employments:
        if row.get("end") is None:
            open_jobs.setdefault(row["person_id"], set()).add(_norm(row.get("company")))
            open_ids.setdefault((row["person_id"], "company"), []).append(row.get("id"))
    photo_shas: dict[str, set[str]] = {}
    for row in photos:
        photo_shas.setdefault(row["person_id"], set()).add(row.get("sha256") or "")
    # "City, Region, Country" locations name the countries; a bare country is not a city.
    countries = {
        _norm(parts[-1])
        for p in profiles
        if len(parts := (p.get("location") or "").split(",")) >= 3
    }

    ops: list[Op] = []
    for p in profiles:
        start = len(ops)
        pid, rid, plat = p["person_id"], p["record_id"], p["platform"]
        person = people.get(pid)
        if not person or not p.get("raw_r2_key"):
            continue

        city = (p.get("location") or "").strip()
        if city and _norm(city) not in countries:
            if _known(_city(city), set(open_locs.get(pid, {}))):
                pass
            elif open_locs.get(pid):
                ops.append(
                    Op(
                        "conflict",
                        pid,
                        rid,
                        plat,
                        city,
                        {
                            "field": "city",
                            "existing": sorted(open_locs[pid].values()),
                            "existing_ids": open_ids.get((pid, "city"), []),
                        },
                    )
                )
            else:
                ops.append(
                    Op("location", pid, rid, plat, city, {"cue": p.get("location_cue") or city})
                )

        work = p.get("work") or []
        company = (work[0] if isinstance(work, list) and work else "").strip() if work else ""
        if company and not _known(_norm(company), open_jobs.get(pid, set())):
            if open_jobs.get(pid):
                ops.append(
                    Op(
                        "conflict",
                        pid,
                        rid,
                        plat,
                        company,
                        {
                            "field": "company",
                            "existing": sorted(open_jobs[pid]),
                            "existing_ids": open_ids.get((pid, "company"), []),
                        },
                    )
                )
            else:
                ops.append(Op("employment", pid, rid, plat, company, {"cue": company}))

        bday = p.get("birthday")
        if bday:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}|--\d{2}-\d{2}", bday):
                existing = person.get("birthday")
                if not existing:
                    ops.append(Op("birthday", pid, rid, plat, bday, {"cue": bday}))
                elif existing != bday and not (
                    existing.startswith("--") and bday.endswith(existing[2:])
                ):
                    ops.append(
                        Op(
                            "conflict",
                            pid,
                            rid,
                            plat,
                            bday,
                            {"field": "birthday", "existing": existing},
                        )
                    )
                elif existing.startswith("--") and len(bday) == 10 and bday.endswith(existing[2:]):
                    ops.append(
                        Op("birthday", pid, rid, plat, bday, {"cue": bday, "upgrades": existing})
                    )
            elif re.fullmatch(r"--\d{2}", bday) and (
                known := [
                    (f, person[f])
                    for f in ("birthday", "slightly_known_birthday")
                    if person.get(f) and _month(person[f]) != bday[2:]
                ]
            ):
                # A month that contradicts a known birthday means one of them is wrong.
                f, existing = known[0]
                ops.append(Op("conflict", pid, rid, plat, bday, {"field": f, "existing": existing}))
            elif (
                re.fullmatch(r"--\d{2}", bday)
                and not person.get("slightly_known_birthday")
                and not person.get("birthday")
            ):
                ops.append(
                    Op(
                        "birthday_month",
                        pid,
                        rid,
                        plat,
                        bday,
                        {"cue": p.get("birthday_cue") or bday},
                    )
                )

        if (
            p.get("avatar_r2_key")
            and p.get("avatar_sha256")
            and p["avatar_sha256"] not in photo_shas.get(pid, set())
        ):
            ops.append(
                Op(
                    "photo",
                    pid,
                    rid,
                    plat,
                    p["avatar_r2_key"],
                    {"sha256": p["avatar_sha256"], "fetched_at": p.get("scraped_at")},
                )
            )
        for op in ops[start:]:
            op.raw_r2_key = p.get("raw_r2_key")
        # Retain legacy IDs, and suppress retries of exact capture evidence
        # (including tombstoned edges) for every supported fact kind.
        targets = {
            "location": ("person_locations", f"loc:{pid}:{rid}", "city"),
            "employment": ("person_employments", f"emp:{pid}:{rid}", "company"),
            "birthday": ("people", pid, "birthday"),
            "birthday_month": ("people", pid, "slightly_known_birthday"),
            "photo": ("person_photos", f"photo:{pid}:{rid}", "r2_key"),
        }
        ops[start:] = [
            op
            for op in ops[start:]
            if op.kind == "conflict"
            or (
                _edge(op, *targets[op.kind], False)["id"] not in edges
                and (
                    f"{FROM_KIND}:{rid}:{targets[op.kind][1]}"
                    + (f":{targets[op.kind][2]}" if targets[op.kind][0] == "people" else "")
                )
                not in edges
            )
        ]
    return ops


# Networks a Partiful profile lists that the estate's platform vocabulary
# already has; the account row itself comes from `reconcile link` on the
# ledger record (or by hand), with the user's word - never from here.
LISTED_ACCOUNTS = {
    "instagram": r"instagram\.com/([A-Za-z0-9._]+)",
    "snapchat": r"snapchat\.com/add/([A-Za-z0-9._-]+)",
    "linkedin": r"linkedin\.com/in/([^/?#]+)",
}


def account_suggestions(
    profiles: list[dict], accounts: list[dict], statuses: dict[str, str]
) -> list[dict]:
    """Accounts a matched person lists on their Partiful profile and the estate
    does not have yet, each with its ledger record when one exists. Read-only."""
    have = {(a["person_id"], a["platform"], (a.get("handle") or "").lower()) for a in accounts}
    out = []
    for p in profiles:
        links = p.get("links")
        if isinstance(links, str):
            try:
                links = json.loads(links)
            except json.JSONDecodeError:
                links = None
        for platform, pattern in LISTED_ACCOUNTS.items():
            for link in links or []:
                m = re.search(pattern, link)
                if not m:
                    continue
                handle = m.group(1).lower()
                if (p["person_id"], platform, handle) in have:
                    continue
                have.add((p["person_id"], platform, handle))
                record = f"{platform}:{handle}"
                out.append(
                    {
                        "person_id": p["person_id"],
                        "platform": platform,
                        "handle": handle,
                        "from_record": p["record_id"],
                        "ledger_record": record if record in statuses else None,
                        "status": statuses.get(record),
                    }
                )
    return out


def load_account_state() -> tuple[list[dict], list[dict], dict[str, str]]:
    profiles = somadata.sql(
        "SELECT p.record_id, p.links, r.person_id FROM people_sync_profiles p "
        "JOIN people_sync_records r ON r.id = p.record_id "
        "WHERE p.platform = 'partiful' AND p.links IS NOT NULL AND p.deleted_at IS NULL "
        "AND r.deleted_at IS NULL AND r.status = 'matched' AND r.person_id IS NOT NULL"
    )
    accounts = somadata.sql(
        "SELECT person_id, platform, handle FROM person_accounts WHERE deleted_at IS NULL"
    )
    statuses = {
        r["id"]: r["status"]
        for r in somadata.sql(
            "SELECT id, status FROM people_sync_records WHERE deleted_at IS NULL "
            f"AND source IN ({', '.join(somadata.sq(k) for k in LISTED_ACCOUNTS)})"
        )
    }
    return profiles, accounts, statuses


def load_event_rows() -> list[dict]:
    """Matched Partiful records with attendance, minus events already promoted."""
    rows = somadata.sql(
        "SELECT r.id AS record_id, r.person_id, r.raw FROM people_sync_records r "
        "WHERE r.source = 'partiful' AND r.status = 'matched' AND r.person_id IS NOT NULL "
        "AND r.deleted_at IS NULL"
    )
    existing = {
        (e["person_id"], e["event_id"])
        for e in somadata.sql(
            "SELECT person_id, event_id FROM person_events WHERE platform = 'partiful'"
        )
    }
    return [{**r, "_existing": existing} for r in rows]


def event_ops(rows: list[dict], edges: set[str]) -> list[Op]:
    """One op per (matched Partiful record, event) not yet promoted."""
    ops = []
    for r in rows:
        existing = r.get("_existing", set())
        try:
            events = json.loads(r["raw"] or "{}").get("events") or []
        except json.JSONDecodeError:
            continue
        for e in events:
            if not e.get("id") or not e.get("capture_key"):
                continue
            if (r["person_id"], e["id"]) in existing:
                continue
            op = Op(
                "event",
                r["person_id"],
                r["record_id"],
                "partiful",
                e["id"],
                {
                    "cue": e.get("title") or e["id"],
                    "title": e.get("title"),
                    "starts_at": e.get("starts_at"),
                    "role": e.get("role") or "went",
                },
                raw_r2_key=e["capture_key"],
            )
            row_id = f"partiful:{e['id']}:{r['person_id']}"
            if _edge(op, "person_events", row_id, None, False)["id"] not in edges:
                ops.append(op)
    return ops


def load_state(
    platforms=PLATFORMS,
) -> tuple[list[dict], dict[str, dict], list[dict], list[dict], list[dict], set[str]]:
    plats = ", ".join(somadata.sq(p) for p in platforms)
    profiles = somadata.sql(
        "SELECT p.record_id, p.platform, p.location, p.work, p.birthday, p.avatar_r2_key, p.avatar_sha256, p.scraped_at, p.raw_r2_key, "
        "r.person_id FROM people_sync_profiles p JOIN people_sync_records r ON r.id = p.record_id "
        f"WHERE p.deleted_at IS NULL AND r.deleted_at IS NULL AND r.status = 'matched' AND r.person_id IS NOT NULL AND p.platform IN ({plats})"
    )
    for p in profiles:
        if isinstance(p.get("work"), str):
            try:
                p["work"] = json.loads(p["work"])
            except json.JSONDecodeError:
                p["work"] = None
    people = {
        r["id"]: r
        for r in somadata.sql(
            "SELECT id, name, birthday, slightly_known_birthday FROM people WHERE deleted_at IS NULL"
        )
    }
    locations = somadata.sql(
        "SELECT id, person_id, city, end FROM person_locations WHERE deleted_at IS NULL"
    )
    employments = somadata.sql(
        "SELECT id, person_id, company, end FROM person_employments WHERE deleted_at IS NULL"
    )
    photos = somadata.sql("SELECT person_id, sha256 FROM person_photos WHERE deleted_at IS NULL")
    edges = {
        e["id"]
        for e in somadata.sql(
            f"SELECT id FROM provenance WHERE from_kind IN ({somadata.sq(FROM_KIND)}, 'takeout')"
        )
    }
    return profiles, people, locations, employments, photos, edges


def _edge(op: Op, to_kind: str, to_ref: str, field_name: str | None, created: bool) -> dict:
    if not op.raw_r2_key:
        raise ValueError("missing capture evidence")
    detail = {"cue": op.detail.get("cue", op.value), "confidence": "high"}
    if created:
        detail["created_row"] = 1
    return {
        "id": capture_edge_id(op.raw_r2_key, to_kind, to_ref, "evidence_of", field_name),
        "from_kind": "takeout",
        "from_ref": op.raw_r2_key,
        "to_kind": to_kind,
        "to_ref": to_ref,
        "field": field_name,
        "rel": "evidence_of",
        "detail": json.dumps(detail),
        "asserted_by": _asserted_by(),
    }


def event_start(display: str | None) -> dict:
    """Preserve platform text. A local clock reading cannot establish UTC."""
    fields = {"start_display": display}
    if display and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", display):
        try:
            start = datetime.fromisoformat(display)
        except ValueError:
            return fields
        fields.update(starts_on=start.date().isoformat(), start_time=display[11:])
    return fields


def apply(ops: list[Op]) -> dict:
    """Write the plan: rows + their edges, one op at a time (each op is
    independently idempotent, so a crash mid-way is a re-run)."""
    if any(not op.raw_r2_key for op in ops if op.kind != "conflict"):
        raise ValueError("missing capture evidence")
    counts: dict[str, int] = {}
    edges: list[dict] = []
    for op in ops:
        if op.kind == "conflict":
            continue
        if op.kind == "location":
            row_id = op.detail.get("row_id") or f"loc:{op.person_id}:{op.record_id}"
            somadata.insert(
                "person_locations",
                [
                    {
                        "id": row_id,
                        "person_id": op.person_id,
                        "city": op.value,
                        "country": None,
                        "start": None,
                        "end": None,
                        "source": op.platform,
                        "notes": None,
                    }
                ],
            )
            edges.append(_edge(op, "person_locations", row_id, "city", True))
        elif op.kind == "employment":
            row_id = op.detail.get("row_id") or f"emp:{op.person_id}:{op.record_id}"
            somadata.insert(
                "person_employments",
                [
                    {
                        "id": row_id,
                        "person_id": op.person_id,
                        "company": op.value,
                        "title": None,
                        "start": None,
                        "end": None,
                        "source": op.platform,
                        "notes": None,
                    }
                ],
            )
            edges.append(_edge(op, "person_employments", row_id, "company", True))
        elif op.kind == "birthday":
            somadata.sql(
                f"UPDATE people SET birthday = {somadata.sq(op.value)} WHERE id = {somadata.sq(op.person_id)}"
            )
            edges.append(_edge(op, "people", op.person_id, "birthday", False))
        elif op.kind == "birthday_month":
            somadata.sql(
                f"UPDATE people SET slightly_known_birthday = {somadata.sq(op.value)} WHERE id = {somadata.sq(op.person_id)}"
            )
            edges.append(_edge(op, "people", op.person_id, "slightly_known_birthday", False))
        elif op.kind == "event":
            row_id = f"partiful:{op.value}:{op.person_id}"
            somadata.insert(
                "person_events",
                [
                    {
                        "id": row_id,
                        "person_id": op.person_id,
                        "platform": op.platform,
                        "event_id": op.value,
                        "title": op.detail.get("title") or op.value,
                        **event_start(op.detail.get("starts_at")),
                        "role": op.detail.get("role") or "went",
                        "url": f"https://partiful.com/e/{op.value}",
                    }
                ],
            )
            edges.append(_edge(op, "person_events", row_id, None, True))
        elif op.kind == "photo":
            row_id = f"photo:{op.person_id}:{op.record_id}"
            somadata.insert(
                "person_photos",
                [
                    {
                        "id": row_id,
                        "person_id": op.person_id,
                        "platform": op.platform,
                        "r2_key": op.value,
                        "sha256": op.detail.get("sha256"),
                        "fetched_at": op.detail.get("fetched_at") or somadata.now_iso(),
                        "notes": None,
                    }
                ],
            )
            edges.append(_edge(op, "person_photos", row_id, "r2_key", True))
        counts[op.kind] = counts.get(op.kind, 0) + 1
    if edges:
        somadata.insert("provenance", edges)
    return counts


def _read_capture(key: str) -> bytes:
    """A retained capture: the local cache first, then the file service."""
    from people_sync import captures, photos

    try:
        return (captures.state_directory() / "captures" / os.path.basename(key)).read_bytes()
    except OSError:
        return photos.get_object(key)


def _classified_company(p: dict) -> bool:
    """A LinkedIn job counts only when its capture classified the org as a
    company; older captures took the first top-card line, often a school."""
    try:
        listed = json.loads(_read_capture(p["raw_r2_key"]))["payload"]["eval"].get("companies")
    except Exception:
        return False
    return p["work"][0] in (listed or [])


def _planned(platforms) -> tuple[tuple, list[Op]]:
    """The current plan, minus conflicts already decided for the same source value."""
    state = load_state(platforms)
    profiles = [
        {**p, "work": None}
        if p["platform"] == "linkedin" and p.get("work") and not _classified_company(p)
        else p
        for p in state[0]
    ]
    decided = {_decision_key(d["record_id"], d["field"], d["cue"]) for d in load_decisions()}
    ops = [
        op
        for op in plan(profiles, *state[1:])
        if op.kind != "conflict"
        or _decision_key(op.record_id, op.detail["field"], op.value) not in decided
    ]
    return state, ops


def run(apply_writes: bool = False, platforms=PLATFORMS, kinds=None) -> dict:
    state, ops = _planned(platforms)
    if "partiful" in platforms:
        ops += event_ops(load_event_rows(), state[-1])
    if kinds:
        ops = [op for op in ops if op.kind == "conflict" or op.kind in kinds]
    summary = {"planned": {}, "conflicts": [], "applied": {}}
    summary["legacy"] = sorted(
        {
            p["record_id"]
            for p in state[0]
            if any(e.startswith(f"{FROM_KIND}:{p['record_id']}:") for e in state[-1])
        }
    )
    summary["missing_evidence"] = sorted(
        {p["record_id"] for p in state[0] if not p.get("raw_r2_key")}
    )
    for op in ops:
        if op.kind == "conflict":
            summary["conflicts"].append(
                {
                    "person_id": op.person_id,
                    "record_id": op.record_id,
                    "platform": op.platform,
                    "value": op.value,
                    **{k: v for k, v in op.detail.items() if k != "existing_ids"},
                }
            )
        else:
            summary["planned"][op.kind] = summary["planned"].get(op.kind, 0) + 1
    summary["ops"] = [
        {
            "kind": o.kind,
            "person_id": o.person_id,
            "record_id": o.record_id,
            "platform": o.platform,
            "value": o.value,
            "raw_r2_key": o.raw_r2_key,
        }
        for o in ops
        if o.kind != "conflict"
    ]
    if "partiful" in platforms:
        summary["accounts"] = account_suggestions(*load_account_state())
    if apply_writes:
        summary["applied"] = apply(ops)
    return summary


# --- remembered conflict decisions ---------------------------------------------

BIRTHDAY_FIELDS = ("birthday", "slightly_known_birthday")
CLOSE_TABLES = {"city": "person_locations", "company": "person_employments"}


def _decision_key(record_id: str, field_name: str, value: str) -> tuple[str, str, str]:
    return record_id, field_name, _norm(value)


def load_decisions() -> list[dict]:
    """Keep-soma decisions: `mentions` edges from a capture to the person, each
    carrying the record, field and source value it settled."""
    out = []
    for row in somadata.sql(
        "SELECT detail FROM provenance WHERE from_kind = 'takeout' AND rel = 'mentions' "
        "AND to_kind = 'people' AND deleted_at IS NULL"
    ):
        try:
            d = json.loads(row.get("detail") or "{}")
        except json.JSONDecodeError:
            continue
        if d.get("decision") == "keep-soma" and d.get("record_id") and d.get("field"):
            out.append(d)
    return out


def _keep_soma_edge(op: Op) -> dict:
    field_name = op.detail["field"]
    existing = op.detail.get("existing")
    detail = {
        "decision": "keep-soma",
        "record_id": op.record_id,
        "field": field_name,
        "cue": op.value,
        "existing": existing,
        "context": f"{op.platform} lists {field_name} {op.value!r}; the owner kept "
        f"{existing!r} in People",
        "confidence": "low",
    }
    return {
        "id": capture_edge_id(op.raw_r2_key, "people", op.person_id, "mentions", field_name),
        "from_kind": "takeout",
        "from_ref": op.raw_r2_key,
        "to_kind": "people",
        "to_ref": op.person_id,
        "field": None,
        "rel": "mentions",
        "detail": json.dumps(detail),
        "asserted_by": _asserted_by(),
    }


def _source_op(op: Op) -> Op:
    """The write that takes the source value: a new open row (the old ones are closed,
    so they stay as history) or the person field (its old value stays in `history`)."""
    f = op.detail["field"]
    if f in CLOSE_TABLES:
        kind = "location" if f == "city" else "employment"
        prefix = "loc" if f == "city" else "emp"
        digest = capture_edge_id(op.raw_r2_key, CLOSE_TABLES[f], op.person_id, "kept", f)[-12:]
        row_id = f"{prefix}:{op.person_id}:{op.record_id}:{digest}"
        return Op(kind, op.person_id, op.record_id, op.platform, op.value,
                  {"cue": op.value, "row_id": row_id}, op.raw_r2_key)  # fmt: skip
    if f == "birthday" and re.fullmatch(r"\d{4}-\d{2}-\d{2}|--\d{2}-\d{2}", op.value):
        return Op("birthday", op.person_id, op.record_id, op.platform, op.value,
                  {"cue": op.value}, op.raw_r2_key)  # fmt: skip
    if f == "slightly_known_birthday":
        return Op("birthday_month", op.person_id, op.record_id, op.platform, op.value,
                  {"cue": op.value}, op.raw_r2_key)  # fmt: skip
    raise ValueError(f"{op.record_id}: a month-only {op.value!r} cannot replace a full birthday")


def resolve(
    keep: str,
    record: str | None = None,
    fields=None,
    platforms=PLATFORMS,
    apply_writes: bool = False,
) -> dict:
    """Decide the listed conflicts matching the filters. `keep="soma"` records the
    source value as a `mentions` edge so the conflict stays quiet until that value
    changes; `keep="source"` writes it losslessly. Birthdays go one record at a time."""
    if keep not in ("soma", "source"):
        raise ValueError("keep is soma or source")
    wanted = set(fields or ())
    if "birthday" in wanted:
        wanted.add("slightly_known_birthday")
    _, ops = _planned(platforms)
    chosen = [
        op
        for op in ops
        if op.kind == "conflict"
        and (record is None or op.record_id == record)
        and (not wanted or op.detail["field"] in wanted)
    ]
    if record is None and any(op.detail["field"] in BIRTHDAY_FIELDS for op in chosen):
        raise ValueError(
            "birthday conflicts are decided one at a time: add --record, or --field city/company"
        )
    if any(not op.raw_r2_key for op in chosen):
        raise ValueError("missing capture evidence")
    writes = [_source_op(op) for op in chosen] if keep == "source" else []
    applied: dict[str, int] = {}
    if apply_writes and chosen:
        if keep == "soma":
            somadata.insert("provenance", [_keep_soma_edge(op) for op in chosen])
            applied["keep-soma"] = len(chosen)
        else:
            today = somadata.now_iso()[:10]
            for op in chosen:
                ids = [i for i in op.detail.get("existing_ids") or [] if i]
                if op.detail["field"] in CLOSE_TABLES and ids:
                    somadata.sql(
                        f"UPDATE {CLOSE_TABLES[op.detail['field']]} SET end = {somadata.sq(today)} "
                        f"WHERE id IN ({', '.join(somadata.sq(i) for i in ids)}) AND end IS NULL"
                    )
            applied = apply(writes)
    return {
        "keep": keep,
        "resolved": [
            {
                "person_id": op.person_id,
                "record_id": op.record_id,
                "platform": op.platform,
                "value": op.value,
                "field": op.detail["field"],
                "existing": op.detail.get("existing"),
            }
            for op in chosen
        ],
        "applied": applied,
    }
