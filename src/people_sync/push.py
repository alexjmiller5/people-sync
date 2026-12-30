"""`people-sync push google`: People owns two fields of every linked Google contact and
writes them one way.

- **Company** = how the user knows the person: their `people.circles`, in order, joined
  with ", " (no circles = no company). A Google company or title that People does not
  hold (not a circle, an employment, or a value this command wrote) blocks the write
  and is printed as a SKIP: record it in People first, so nothing is lost.
- **Photo** = the `person_photos` row `people.contact_photo_id` names. Nothing is
  uploaded for a person without one. A picture Google already shows (the same bytes at
  full size) is only marked; anything else goes through port's `updateContactPhoto`
  call and its read-back.

- **Contact** = names (never the middle name; `people.google_contacts_name` when set), phones, emails, current postal addresses and birthday from soma
  (`contact` module), written only onto contacts `pull google` marked as reviewed and
  Google has not changed since.

`--field company|photo|contact` limits a run (repeatable; default: all three).

What this command wrote is marked in the contact's own `clientData`
(`people-sync.company`, `people-sync.photo` = the picture's sha256), so a rerun writes
only what changed in People, re-uploads a picture removed in Google, and may replace a
company it wrote itself. Reads and writes go through gog's `gog api call` in People API
batches of 200 (`getBatchGet`, `batchUpdateContacts`). Dry run by default.
"""

import argparse
import hashlib
import json
import re

from people_sync import phone, photos, port, somadata
from people_sync.google_cleanup import company

PEOPLE_SQL = f"""
SELECT p.id, p.name, p.first_name, p.middle_name, p.last_name, p.nickname, p.birthday,
  p.google_contacts_name,
  {somadata.circle_names_sql()} AS circles, p.contact_photo_id, ph.sha256 AS photo_sha,
  ph.r2_key AS photo_key, g.source_id AS google_id
FROM people p
JOIN person_accounts g ON g.person_id = p.id AND g.platform = 'google_contacts'
  AND g.deleted_at IS NULL AND g.source_id IS NOT NULL
LEFT JOIN person_photos ph ON ph.id = p.contact_photo_id AND ph.person_id = p.id
  AND ph.deleted_at IS NULL
WHERE p.deleted_at IS NULL
ORDER BY p.name, p.id, g.source_id
"""
EMPLOYMENTS_SQL = (
    "SELECT person_id, company, title FROM person_employments WHERE deleted_at IS NULL"
)
COMPANY_KEY = "people-sync.company"
PHOTO_KEY = "people-sync.photo"
BATCH = 200
API = ["api", "call", "people", "v1"]


FIELDS = ("company", "photo", "contact")
CONTACT_MASK = "names,phoneNumbers,emailAddresses,addresses,birthdays"
READ_FIELDS = f"organizations,photos,clientData,metadata,{CONTACT_MASK}"


def _norm(value: str | None) -> str:
    return (value or "").replace("\u2019", "'").strip().casefold()


def full_size(url: str) -> str:
    """A Google photo URL at its original size (`=s0` replaces any size suffix)."""
    return re.sub(r"=s\d+(-c)?$", "", url) + "=s0"


def google_photo(contact: dict, source: str = "CONTACT") -> str | None:
    """The full-size URL of the contact's own (non-default) photo from `source`
    (CONTACT = set on the contact, PROFILE = the person's own Google profile)."""
    for p in contact.get("photos") or []:
        if (
            not p.get("default")
            and ((p.get("metadata") or {}).get("source") or {}).get("type") == source
            and p.get("url")
        ):
            return full_size(p["url"])
    return None


def _client(contact: dict) -> dict[str, str]:
    return {e.get("key"): e.get("value") for e in contact.get("clientData") or []}


def _orgs(contact: dict) -> list[tuple[str, str]]:
    return [
        (o.get("name") or "", o.get("title") or "")
        for o in contact.get("organizations") or []
        if o.get("name") or o.get("title")
    ]


def company_gaps(want, contact, names: set[str], titles: set[str]) -> list[str]:
    """Google values the write would lose: neither in People nor written by this command."""
    ours = _client(contact).get(COMPANY_KEY)
    gaps = []
    for name, title in _orgs(contact):
        held = _norm(name) in (_norm(want), _norm(ours)) or all(
            _norm(p) in names for p in name.split(", ")
        )
        if name and not held:
            gaps.append(f"Google company {name!r} is not in People")
        if title and _norm(title) not in titles:
            gaps.append(f"Google title {title!r} is not in People")
    return gaps


def read(resources: list[str], *, fields: str = READ_FIELDS) -> dict[str, dict | int]:
    """{resource: person, or the HTTP status it failed with}."""
    out: dict[str, dict | int] = {}
    for i in range(0, len(resources), BATCH):
        params = {
            "resourceNames": resources[i : i + BATCH],
            "personFields": fields,
        }
        got = json.loads(port._gog([*API, "people.getBatchGet", "--params", json.dumps(params)]))
        for r in got.get("responses") or []:
            ok = r.get("httpStatusCode", 200) == 200 and r.get("person")
            out[r["requestedResourceName"]] = r["person"] if ok else r.get("httpStatusCode", 0)
    return out


def _upload(resource: str, row: dict) -> bool:
    try:
        image = photos.get_object(row["photo_key"])
        if hashlib.sha256(image).hexdigest() != row["photo_sha"]:
            raise port.PhotoError("the stored photo does not match its hash")
        port.upload_photo(resource, image)
    except (port.PhotoError, port.GogError) as exc:
        print(f"  PHOTO FAILED {resource}: {exc}")
        return False
    print(f"  PHOTO {resource}: uploaded and read back")
    return True


def _mask(w: dict) -> str:
    parts = (["organizations"] if "company" in w else []) + (
        [CONTACT_MASK] if "contact" in w else []
    )
    if "phones" in w:
        parts.append("phoneNumbers")
    return ",".join([*parts, "clientData"])


def _update(writes: list[dict], contacts: dict[str, dict]) -> int:
    """One batchUpdateContacts per mask and batch; each result is checked field by field."""
    from people_sync import contact as contact_fields

    verified = 0
    for mask in dict.fromkeys(_mask(w) for w in writes):
        group = [w for w in writes if _mask(w) == mask]
        for i in range(0, len(group), BATCH):
            body = {"contacts": {}, "updateMask": mask, "readMask": mask}
            if "phones" in group[i]:
                body["sources"] = ["READ_SOURCE_TYPE_CONTACT"]
            for w in group[i : i + BATCH]:
                contact = contacts[w["resource"]]
                client = {k: v for k, v in _client(contact).items() if k not in w["client"]}
                client.update({k: v for k, v in w["client"].items() if v is not None})
                person = {
                    "etag": contact["etag"],
                    "clientData": [{"key": k, "value": v} for k, v in client.items()],
                }
                if "company" in w:
                    person["organizations"] = [{"name": w["company"]}] if w["company"] else []
                person |= w.get("contact") or {}
                if "phones" in w:
                    person["phoneNumbers"] = w["phones"]
                    sources = [
                        source
                        for source in (contact.get("metadata") or {}).get("sources", [])
                        if source.get("type") == "CONTACT"
                    ]
                    if sources:
                        person["metadata"] = {"sources": sources}
                body["contacts"][w["resource"]] = person
            args = [*API, "people.batchUpdateContacts", "--body", "@/dev/stdin"]
            got = json.loads(port._gog([*args, "--allow-write", "--force"], json.dumps(body)))
            results = got.get("updateResult") or {}
            for w in group[i : i + BATCH]:
                person = (results.get(w["resource"]) or {}).get("person") or {}
                problems = []
                if "company" in w and [n for n, _ in _orgs(person)] != (
                    [w["company"]] if w["company"] else []
                ):
                    problems.append("company")
                want = (w["client"].get(contact_fields.MARK_KEY) or "").rpartition(":")[2]
                if (
                    "contact" in w
                    and contact_fields.fingerprint(contact_fields.google_state(person)) != want
                ):
                    problems.append("contact fields")
                expected = w.get("phones")
                if expected is None and "contact" in w:
                    expected = w["contact"]["phoneNumbers"]
                if expected is not None and phone.typed_values(
                    person.get("phoneNumbers") or []
                ) != phone.typed_values(expected):
                    problems.append("phone values or types")
                client = _client(person)
                if any(client.get(k) != v for k, v in w["client"].items()):
                    problems.append("marker")
                if problems:
                    print(f"  VERIFY FAILED {w['resource']}: {', '.join(problems)} not as written")
                else:
                    print(f"  WROTE {w['resource']}")
                    verified += 1
    return verified


def run(
    people: list[str], apply: bool, fields: tuple[str, ...] = FIELDS, nickname_file=None
) -> None:
    rows = somadata.sql(PEOPLE_SQL)
    if people:
        rows = [r for r in rows if r["id"] in people]
    if "contact" in fields:
        from people_sync import nicknames

        rows = nicknames.review(rows, nickname_file)
    names: dict[str, set[str]] = {}
    titles: dict[str, set[str]] = {}
    for e in somadata.sql(EMPLOYMENTS_SQL):
        names.setdefault(e["person_id"], set()).add(_norm(e.get("company")))
        titles.setdefault(e["person_id"], set()).add(_norm(e.get("title")))
    contacts = read(list(dict.fromkeys(r["google_id"] for r in rows)))
    states = {}
    if "contact" in fields:
        from people_sync import contact as contact_fields

        states = contact_fields.soma_states(list({r["id"]: r for r in rows}.values()))
    writes, uploads = [], []
    synced = skipped = unpulled = 0
    for row in rows:
        resource, who = row["google_id"], f"{row['name']} ({row['id']})"
        contact = contacts.get(resource)
        if not isinstance(contact, dict):
            skipped += 1
            print(f"SKIP {who} -> {resource}: Google did not return it ({contact})")
            continue
        want = company(row["circles"])
        circles = {_norm(c) for c in json.loads(row["circles"] or "[]")}
        change: dict = {"resource": resource, "client": {}}
        waiting = False  # contact fields wait for a pull: not in sync
        lines = []
        have = [n for n, _ in _orgs(contact)]
        if "company" in fields and (
            have != ([want] if want else []) or any(t for _, t in _orgs(contact))
        ):
            gaps = company_gaps(
                want, contact, circles | names.get(row["id"], set()), titles.get(row["id"], set())
            )
            if gaps:  # the photo can still go; the company waits for People
                skipped += 1
                print(f"SKIP {who} -> {resource}: {'; '.join(gaps)}")
            else:
                change["company"] = want
                change["client"][COMPANY_KEY] = want
                shown = "; ".join(
                    f"{n!r}" + (f" (title {t!r})" if t else "") for n, t in _orgs(contact)
                )
                lines.append(f"  company: {shown or 'none'} -> {repr(want) if want else 'none'}")
        if "photo" not in fields:
            pass
        elif row["contact_photo_id"] and not row["photo_sha"]:
            lines.append("  photo: skipped (contact_photo_id names no live photo of theirs)")
        elif row["photo_sha"] and not (
            port.own_photo(contact) and _client(contact).get(PHOTO_KEY) == row["photo_sha"]
        ):
            url = google_photo(contact)
            shown = url and photos.fetch_url_photo(url)
            if shown and hashlib.sha256(shown).hexdigest() == row["photo_sha"]:
                lines.append("  photo: already in Google (mark only)")
                change["client"][PHOTO_KEY] = row["photo_sha"]
            else:
                lines.append("  photo: yes (will upload)")
                uploads.append((change, row))
        if "contact" in fields:
            status = contact_fields.status_of(contact, row["id"])
            desired = states[row["id"]].copy()
            desired["names"] = desired["export_names"]
            if status == "new":
                unpulled += 1
                waiting = True
            elif status == "changed":
                skipped += 1
                lines.append(
                    "  contact: skipped (Google changed since the last pull: "
                    "run `people-sync pull google`)"
                )
            else:
                current = contact_fields.google_state(contact)
                planned, phone_review = contact_fields.google_phone_plan(contact, desired)
                raw_phones = phone.stored(contact)
                if any(not phone.has_calling_code(p["value"]) for p in planned):
                    lines.extend(f"  {note}" for note in phone_review)
                    lines.append("  contact: skipped (phone calling code needs review)")
                    skipped += 1
                elif phone.typed_values(planned) != phone.typed_values(raw_phones):
                    lines.extend(f"  {note}" for note in phone_review)
                    if apply and not people:
                        lines.append("  phones: skipped (apply reviewed changes with --person)")
                        skipped += 1
                    else:
                        change["phones"] = planned
                        reviewed = contact | {"phoneNumbers": planned}
                        change["client"][contact_fields.MARK_KEY] = contact_fields.mark(
                            row["id"], contact_fields.google_state(reviewed)
                        )
                elif contact_fields.fingerprint(desired) != contact_fields.fingerprint(current):
                    payload = contact_fields.to_google(desired)
                    if any(not phone.has_calling_code(p["value"]) for p in payload["phoneNumbers"]):
                        lines.append("  contact: skipped (Soma phone calling code needs review)")
                        skipped += 1
                    else:
                        lines.append(
                            "  name parts: "
                            + json.dumps(current["names"], ensure_ascii=False)
                            + " -> "
                            + json.dumps(desired["names"], ensure_ascii=False)
                        )
                        change["contact"] = payload
                        change["client"][contact_fields.MARK_KEY] = contact_fields.mark(
                            row["id"], desired
                        )
                        lines.append(
                            f"  contact: names, {len(desired['phones'])} phone(s), "
                            f"{len(desired['emails'])} email(s), {len(desired['addresses'])} address(es), "
                            f"birthday {'yes' if desired['birthday'] else 'no'}"
                        )
        if not lines:
            synced += 0 if waiting else 1
            continue
        print(f"PUSH {who} -> {resource}")
        print("\n".join(lines))
        if "company" in change or change["client"] or (uploads and uploads[-1][0] is change):
            writes.append(change)
    if apply:
        done = [c["resource"] for c, row in uploads if _upload(c["resource"], row)]
        for change, row in uploads:
            if change["resource"] in done:
                change["client"][PHOTO_KEY] = row["photo_sha"]
        if done:
            refreshed = read(done)  # an upload changes the etag
            for change in writes:
                resource = change["resource"]
                if "phones" not in change or resource not in done:
                    continue
                latest = refreshed.get(resource)
                if not isinstance(latest, dict) or (
                    phone.stored(latest) != phone.stored(contacts[resource])
                    or contact_fields.status_of(
                        latest,
                        _client(contacts[resource])[contact_fields.MARK_KEY].rpartition(":")[0],
                    )
                    != "unchanged"
                ):
                    change.pop("phones")
                    change["client"].pop(contact_fields.MARK_KEY)
                    print(f"SKIP {resource}: contact changed during photo upload; preview again")
                    skipped += 1
            contacts.update(refreshed)
        writes = [
            w for w in writes if w["client"] and isinstance(contacts.get(w["resource"]), dict)
        ]
        updated = _update(writes, contacts)
    else:
        updated = len(writes)
    noun = "contact" if updated == 1 else "contacts"
    verb = "updated and verified" if apply else "to update"
    tail = f", {unpulled} never pulled (contact fields wait for `pull google`)" if unpulled else ""
    print(f"\n{updated} {noun} {verb}, {skipped} skipped, {synced} in sync{tail}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="people-sync push",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("target", choices=("google",), help="the address book to write")
    parser.add_argument(
        "--person", action="append", default=[], help="limit to a people.id (repeatable)"
    )
    parser.add_argument(
        "--field", action="append", choices=FIELDS, help="limit to one field (repeatable)"
    )
    parser.add_argument("--apply", action="store_true", help="write (default: preview)")
    parser.add_argument(
        "--nicknames", help="reviewed nickname decisions JSON (default: XDG config)"
    )
    args = parser.parse_args(argv)
    if args.nicknames:
        run(args.person, args.apply, tuple(args.field or FIELDS), args.nicknames)
    else:
        run(args.person, args.apply, tuple(args.field or FIELDS))
