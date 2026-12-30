"""`people-sync port google`: give every person known only from an Apple card a Google
contact. Apple Contacts is the inbox, Google the address book.

Candidates are live people with an `apple_contacts` account and no `google_contacts`
one. Each linked Apple card is read from the address books (this Mac's and, with
PEOPLE_SYNC_ADDRESSBOOK_HOST, another Mac's over ssh) and held in memory only: phone
numbers, emails and the birthday never reach soma, a log, a capture or stdout. The name
written is the reviewed one in `people`, never the Apple name fields, which often carry
context ("X's Friend", a role). Org, notes, Apple-card nickname and addresses stay out of Google
and are listed as skipped.

Dry run by default. `--apply` creates one contact per People API batch call (gog
documents no input/output order inside a batch), records `google_contacts:<resource>`
in the ledger right away (pending, raw = the Apple record ids it was ported from, with
an imported_from edge from each), reads the contact back, and links it through
`reconcile link` only when the read-back matches. A rerun resumes a recorded but
unlinked port instead of creating a duplicate. The Apple card is never touched.

The card's photo (the full image, else the thumbnail; the larger across cards) follows
the linked contact through the People API's updateContactPhoto, called with gog's
generic `gog api call`; the request body reaches gog on stdin. `--photos-only` gives
already-ported people whose Google contact shows only the default photo their Apple
photo. Image bytes stay in memory and on that pipe, never on argv, stdout or disk.
"""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

from people_sync import comm, nicknames, phone, reconcile, somadata

CANDIDATES_SQL = """
SELECT p.id, p.name, p.first_name, p.middle_name, p.last_name, p.nickname,
  p.google_contacts_name, a.source_id AS apple_id
FROM people p
JOIN person_accounts a ON a.person_id = p.id AND a.platform = 'apple_contacts'
  AND a.deleted_at IS NULL AND a.source_id IS NOT NULL
WHERE p.deleted_at IS NULL
  AND NOT EXISTS (SELECT 1 FROM person_accounts g WHERE g.person_id = p.id
                  AND g.platform = 'google_contacts' AND g.deleted_at IS NULL)
ORDER BY p.name, p.id, a.source_id
"""
# --photos-only: people whose Apple card was already ported (or matched) to Google.
PORTED_SQL = """
SELECT p.id, p.name, a.source_id AS apple_id, g.source_id AS google_id
FROM people p
JOIN person_accounts a ON a.person_id = p.id AND a.platform = 'apple_contacts'
  AND a.deleted_at IS NULL AND a.source_id IS NOT NULL
JOIN person_accounts g ON g.person_id = p.id AND g.platform = 'google_contacts'
  AND g.deleted_at IS NULL AND g.source_id IS NOT NULL
WHERE p.deleted_at IS NULL
ORDER BY p.name, p.id, a.source_id, g.source_id
"""

_APPLE_ID = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}:ABPerson")
_DATE = "r.ZBIRTHDAY + 978307200, 'unixepoch', 'localtime'"
# Values leave SQLite only for what is written or previewed; a note only as a presence flag.
_CARD_SQL = f"""
SELECT r.ZUNIQUEID AS apple, r.ZFIRSTNAME AS first, r.ZMIDDLENAME AS middle,
  r.ZLASTNAME AS last,
  CASE WHEN r.ZBIRTHDAY IS NULL THEN NULL
       WHEN strftime('%Y', {_DATE}) < '1900' THEN strftime('--%m-%d', {_DATE})
       ELSE date({_DATE}) END AS birthday,
  (SELECT json_group_array(json_object('value', v, 'label', l)) FROM
     (SELECT ZFULLNUMBER AS v, ZLABEL AS l FROM ZABCDPHONENUMBER
      WHERE ZOWNER = r.Z_PK AND ZFULLNUMBER <> '' ORDER BY ZORDERINGINDEX)) AS phones,
  (SELECT json_group_array(json_object('value', v, 'label', l)) FROM
     (SELECT ZADDRESS AS v, ZLABEL AS l FROM ZABCDEMAILADDRESS
      WHERE ZOWNER = r.Z_PK AND ZADDRESS <> '' ORDER BY ZORDERINGINDEX)) AS emails,
  r.ZORGANIZATION AS org, r.ZJOBTITLE AS title, r.ZNICKNAME AS nick,
  EXISTS (SELECT 1 FROM ZABCDNOTE WHERE ZCONTACT = r.Z_PK AND COALESCE(ZTEXT, '') <> '')
    AS has_note,
  (SELECT count(*) FROM ZABCDPOSTALADDRESS WHERE ZOWNER = r.Z_PK) AS addresses,
  nullif(hex(r.ZIMAGEDATA), '') AS image, nullif(hex(r.ZTHUMBNAILIMAGEDATA), '') AS thumbnail
FROM ZABCDRECORD r WHERE r.ZUNIQUEID IN ({{ids}})
"""

# Apple's stored phone labels -> People API phone types. iPhone is a mobile by name.
PHONE_TYPES = {
    "_$!<Mobile>!$_": "mobile",
    "iPhone": "mobile",
    "_$!<Home>!$_": "home",
    "_$!<Work>!$_": "work",
    "_$!<Main>!$_": "main",
    "_$!<HomeFAX>!$_": "homeFax",
    "_$!<WorkFAX>!$_": "workFax",
    "_$!<OtherFAX>!$_": "otherFax",
    "_$!<Pager>!$_": "pager",
    "_$!<Other>!$_": "other",
}
EMAIL_TYPES = {"_$!<Home>!$_": "home", "_$!<Work>!$_": "work", "_$!<Other>!$_": "other"}
NAME_KEYS = (
    ("first_name", "givenName"),
    ("middle_name", "middleName"),
    ("last_name", "familyName"),
)
ASSERTED_BY = "script:people-sync port google"
PHOTO_METHOD = ["api", "call", "people", "v1", "people.updateContactPhoto"]
_RESOURCE = re.compile(r"people/c[0-9A-Za-z_-]+")


class GogError(RuntimeError):
    def __init__(self, what: str, resource: str | None = None):
        self.resource = resource
        super().__init__(what + (f" (it may have created {resource})" if resource else ""))


class PhotoError(RuntimeError):
    """A photo that was not set; the message names no value or image byte."""


def phone_type(label: str | None) -> tuple[str, bool]:
    """(People API type, assumed): an unknown label on a person's number is a mobile."""
    known = PHONE_TYPES.get(label or "")
    return (known, False) if known else ("mobile", True)


_INVISIBLE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _clean(value: str) -> str:
    """Obvious noise only: surrounding whitespace and invisible direction marks."""
    return _INVISIBLE.sub("", value).strip()


def _phone_key(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits


def read_cards(apple_ids: list[str]) -> tuple[list[dict], list[str]]:
    ids = [i for i in apple_ids if _APPLE_ID.fullmatch(i)]
    if not ids:
        return [], []
    return comm.read_address_books(_CARD_SQL.format(ids=",".join(f"'{i}'" for i in ids)))


def card_photo(card: dict) -> tuple[bytes, bool] | None:
    """(image bytes, is the full image) of a card: the full image, else the thumbnail.
    Core Data puts a marker byte before each blob: 0x01 = the bytes follow inline,
    0x02 = they live in an external file named by the NUL-terminated UUID that follows."""
    for key, full in (("image", True), ("thumbnail", False)):
        blob = bytes.fromhex(card.get(key) or "")
        if blob[:1] == b"\x01" and len(blob) > 1:
            return blob[1:], full
        if blob[:1] == b"\x02":
            data = comm.read_external_data(blob[1:].split(b"\0")[0].decode("ascii", "replace"))
            if data:
                return data, full
    return None


def _pick_photo(cards: list[dict]) -> tuple[bool, bytes | None]:
    """(any card has a photo, the bytes to upload): full images first, then the larger."""
    photos = [p for p in map(card_photo, cards) if p]
    best = max(photos, key=lambda p: (p[1], len(p[0])))[0] if photos else None
    return any(c.get("image") or c.get("thumbnail") for c in cards), best


def name_parts(person: dict, cards: list[dict]) -> tuple[dict, list[str]]:
    """The reviewed People name as People API name parts, plus what to flag."""
    flags = []
    parts = {key: person[col] for col, key in NAME_KEYS if person.get(col)}
    if not parts:
        words = (person.get("name") or "").split()
        parts = {"givenName": words[0]} if words else {}
        if len(words) > 1:
            parts = {"givenName": words[0], "familyName": " ".join(words[1:])}
            flags.append("People has no name parts; split from its name as given/family")
    spelled = " ".join(parts[k] for _, k in NAME_KEYS if parts.get(k))
    if spelled != (person.get("name") or ""):
        flags.append(f"name parts {spelled!r} do not spell the People name {person.get('name')!r}")
    for card in cards:
        apple = [card.get(k) or None for k in ("first", "middle", "last")]
        shown = " ".join(p for p in apple if p)
        flag = f"Apple card name {shown!r} differs from People; People's is written"
        if apple != [parts.get(k) for _, k in NAME_KEYS] and flag not in flags:
            flags.append(flag)
    if exception := nicknames.exception(person):
        names = {"givenName": exception["given"], "familyName": exception["family"]}
        return {k: v for k, v in names.items() if v}, flags
    given = nicknames.given(person, parts.get("givenName"))
    if given:
        parts["givenName"] = given
    if len(parts) > 1:
        parts.pop("middleName", None)  # middle names stay in soma
    return parts, flags


@dataclass
class Plan:
    person_id: str
    name: str
    apple_ids: list[str]
    body: dict = field(default_factory=dict)
    phone_labels: list[str] = field(default_factory=list)
    photo: bool = False
    image: bytes | None = field(default=None, repr=False)
    flags: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    skip: str | None = None
    phone_review: bool = False
    phone_hold: bool = False

    @property
    def assumed(self) -> int:
        return self.phone_labels.count("assumed mobile")

    @property
    def record_ids(self) -> list[str]:
        return ["apple_contacts:" + i for i in self.apple_ids]


def _birthday(values: list[str]) -> tuple[dict | None, bool]:
    """(People API date, conflict) from `YYYY-MM-DD` / `--MM-DD` values. A yearless
    value agrees with a dated one on the same day: an unknown year is not a conflict."""
    days = {v[-5:] for v in values}
    years = {v[:4] for v in values if not v.startswith("--")}
    if len(days) > 1 or len(years) > 1:
        return None, True
    if not values:
        return None, False
    month, day = (int(x) for x in days.pop().split("-"))
    return ({"year": int(years.pop())} if years else {}) | {"month": month, "day": day}, False


def _distinct(cards: list[dict], *keys: str) -> list[str]:
    out = []
    for card in cards:
        for key in keys:
            value = _clean(card.get(key) or "")
            if value and value not in out:
                out.append(value)
    return out


def plan_person(
    rows: list[dict], cards: list[dict], books: list[str] = (), soma_phones: tuple = ()
) -> Plan:
    """One person's contact body from every linked card, distinct values merged."""
    person = rows[0]
    apple_ids = [r["apple_id"] for r in rows]
    plan = Plan(person["id"], person["name"], apple_ids)
    found = [c for c in cards if c["apple"] in apple_ids]
    missing = len(set(apple_ids) - {c["apple"] for c in found})
    if missing:
        read = ", ".join(books) or "none"
        plan.skip = f"{missing} of {len(apple_ids)} Apple cards not in the books read ({read})"
        return plan
    parts, plan.flags = name_parts(person, found)
    phones: dict[tuple, dict] = {}
    emails: dict[str, dict] = {}
    apple_phones = [item for card in found for item in json.loads(card.get("phones") or "[]")]
    evidence = [_clean(item["value"]) for item in apple_phones]
    evidence += [row["number"] for row in soma_phones]
    for item in apple_phones:
        original = _clean(item["value"])
        if not original:
            continue
        candidates = {
            number
            for source in evidence
            if (number := phone.international(original, source)) != original
        }
        value = next(iter(candidates)) if len(candidates) == 1 else original
        if value != original:
            plan.phone_review = True
            flag = "explicit calling code proposed from matching phone evidence"
            if flag not in plan.flags:
                plan.flags.append(flag)
        kind, assumed = phone_type(item.get("label"))
        labels = {
            row["label"]
            for row in soma_phones
            if row.get("label")
            and phone.parts(row["number"])[0] == phone.parts(value)[0]
            and phone.parts(row["number"])[1] in ("", phone.parts(value)[1])
        }
        if len(labels) == 1:
            reviewed_label = next(iter(labels))
            if not assumed and kind != reviewed_label:
                plan.phone_review = True
                flag = "phone type differs from Soma; confirm the proposed Soma type"
                if flag not in plan.flags:
                    plan.flags.append(flag)
            kind, assumed = reviewed_label, False
        elif len(labels) > 1:
            plan.phone_hold = True
            flag = "phone types disagree in Soma; review the source labels"
            if flag not in plan.flags:
                plan.flags.append(flag)
        old = phones.setdefault(
            phone.parts(value), {"value": value, "type": kind, "assumed": assumed}
        )
        if phone.has_calling_code(original):
            old["value"] = original
        if old["assumed"] and not assumed:
            old.update(type=kind, assumed=False)
        elif not (old["assumed"] or assumed) and old["type"] != kind:
            plan.phone_hold = True
            flag = "phone types disagree across Apple cards; review the source labels"
            if flag not in plan.flags:
                plan.flags.append(flag)
    for card in found:
        for item in json.loads(card.get("emails") or "[]"):
            value = _clean(item["value"])
            entry = emails.setdefault(value.casefold(), {"value": value})
            kind = EMAIL_TYPES.get(item.get("label") or "")
            if kind and "type" not in entry:
                entry["type"] = kind
    date, conflict = _birthday([c["birthday"] for c in found if c.get("birthday")])
    if not (phones or emails or date or conflict):
        plan.skip = "nothing to port: the Apple card has no phone, email or birthday"
        return plan
    plan.body = {"names": [parts]}
    if phones:
        plan.body["phoneNumbers"] = [
            {"value": p["value"], "type": p["type"]} for p in phones.values()
        ]
        plan.phone_labels = [
            "assumed mobile" if p["assumed"] else p["type"] for p in phones.values()
        ]
        unresolved = sum(not phone.has_calling_code(p["value"]) for p in phones.values())
        if unresolved:
            plan.phone_hold = True
            plan.flags.append(f"{unresolved} phone(s): calling code needs review")
    if emails:
        plan.body["emailAddresses"] = list(emails.values())
    if date:
        plan.body["birthdays"] = [{"date": date}]
    if conflict:
        plan.flags.append("the Apple cards disagree on the birthday; none is written")
    plan.photo, plan.image = _pick_photo(found)
    org = _distinct(found, "org", "title")
    if org:
        plan.skipped.append(f"org/title {', '.join(map(repr, org))} (context stays in People)")
    nick = _distinct(found, "nick")
    if nick:
        plan.skipped.append(f"nickname {', '.join(map(repr, nick))} (People holds nicknames)")
    if any(c.get("has_note") for c in found):
        plan.skipped.append("note (context stays in People)")
    addresses = sum(c.get("addresses") or 0 for c in found)
    if addresses:
        noun = "address" if addresses == 1 else "addresses"
        plan.skipped.append(f"{addresses} postal {noun} (not ported; add in Google by hand)")
    return plan


def _gog(args: list[str], stdin: str | None = None) -> str:
    proc = subprocess.run(
        ["gog", *args, "-j", "--no-input", "--gmail-no-send"],
        input=stdin,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        # The output can hold contact values: only a resource name leaves it.
        found = re.search(r"people/c[0-9A-Za-z_-]+", proc.stdout or "")
        raise GogError("gog " + " ".join(args[:3]) + " failed", found and found.group(0))
    return proc.stdout


def create(body: dict) -> str:
    out = json.loads(_gog(["contacts", "batch", "create", "--from-file", "-"], json.dumps([body])))
    batch = (out.get("batches") or [{}])[0]
    created = (batch.get("response") or {}).get("createdPeople") or []
    resource = ((created[0] if created else {}).get("person") or {}).get("resourceName")
    if out.get("completed") != 1 or batch.get("state") != "completed" or not resource:
        raise GogError("contacts batch create was not confirmed", resource)
    return resource


def verify(body: dict, person: dict) -> list[str]:
    """What the read-back contact lacks, named by field only - never by value."""
    problems = []
    name = (person.get("names") or [{}])[0]
    if any(name.get(k) != body["names"][0].get(k) for _, k in NAME_KEYS):
        problems.append("name")

    if len(phone.stored(person)) != len(body.get("phoneNumbers") or []):
        problems.append("phone count")
    elif phone.values(phone.stored(person)) != phone.values(body.get("phoneNumbers") or []):
        problems.append("phone values")
    elif phone.typed_values(phone.stored(person)) != phone.typed_values(
        body.get("phoneNumbers") or []
    ):
        problems.append("phone types")

    def addresses(p):
        return sorted(x["value"].casefold() for x in p.get("emailAddresses") or [])

    if addresses(person) != addresses(body):
        problems.append("emails")
    got = [b.get("date") for b in person.get("birthdays") or []]
    if got != [b["date"] for b in body.get("birthdays") or []]:
        problems.append("birthday")
    return problems


def own_photo(person: dict) -> bool:
    """A photo set on the contact itself, not Google's generated default."""
    return any(
        not p.get("default")
        and ((p.get("metadata") or {}).get("source") or {}).get("type") == "CONTACT"
        for p in person.get("photos") or []
    )


def upload_photo(resource: str, image: bytes) -> None:
    """Set the contact's photo through `gog api call`, then read it back: done only when
    a non-default contact photo shows. gog reads the body from /dev/stdin (its `@-` is
    not stdin), so the bytes never touch argv or disk."""
    if not _RESOURCE.fullmatch(resource):
        raise PhotoError(f"{resource!r} is not a contact resource")
    body = {"photoBytes": base64.b64encode(image).decode(), "personFields": "photos"}
    args = [*PHOTO_METHOD, "--params", json.dumps({"resourceName": resource})]
    try:
        _gog([*args, "--body", "@/dev/stdin", "--allow-write", "--force"], json.dumps(body))
    except GogError:
        raise PhotoError("updateContactPhoto through gog failed") from None
    if not own_photo(json.loads(_gog(["contacts", "raw", resource]))):
        raise PhotoError("the read-back shows only the default photo")


def _photo_status(photo: bool, image: bytes | None) -> str:
    if not photo:
        return "no"
    if image is None:
        return "skipped (the Apple image could not be read; add it in Google by hand)"
    return "yes (will upload)"


def _put_photo(person_id: str, resource: str, image: bytes) -> bool:
    try:
        upload_photo(resource, image)
    except (PhotoError, GogError) as exc:
        print(
            f"  PHOTO FAILED {resource}: {exc}; retry with `people-sync port google "
            f"--photos-only --person {person_id} --apply`"
        )
        return False
    print(f"  PHOTO {resource}: uploaded and read back")
    return True


def _record_port(plan: Plan, resource: str) -> str:
    record_id = f"google_contacts:{resource}"
    now = somadata.now_iso()
    somadata.insert(
        "people_sync_records",
        [
            {
                "id": record_id,
                "source": "google_contacts",
                "source_id": resource,
                "handle": None,
                "name": " ".join(
                    plan.body["names"][0][k] for _, k in NAME_KEYS if plan.body["names"][0].get(k)
                ),
                "raw": json.dumps({"ported_from": plan.record_ids}),
                "follows_me": None,
                "i_follow": None,
                "status": "pending",
                "person_id": None,
                "suggested_person_id": None,
                "first_seen": now,
                "last_seen": now,
            }
        ],
    )
    return record_id


def _edges(plan: Plan, record_id: str) -> None:
    """An imported_from edge from each Apple record, inserted only where missing."""
    rows = {
        f"people_sync_records:{apple}:people_sync_records:{record_id}": apple
        for apple in plan.record_ids
    }
    ids = ",".join(somadata.sq(i) for i in rows)
    have = {r["id"] for r in somadata.sql(f"SELECT id FROM provenance WHERE id IN ({ids})")}
    missing = [
        {
            "id": edge_id,
            "from_kind": "people_sync_records",
            "from_ref": apple,
            "to_kind": "people_sync_records",
            "to_ref": record_id,
            "rel": "imported_from",
            "field": None,
            "detail": json.dumps(
                {"cue": "Google contact created from this Apple card", "confidence": "high"}
            ),
            "asserted_by": os.environ.get("PEOPLE_SYNC_ASSERTED_BY") or ASSERTED_BY,
        }
        for edge_id, apple in rows.items()
        if edge_id not in have
    ]
    if missing:
        somadata.insert("provenance", missing)


def _resumable() -> dict[str, dict]:
    """{Apple record id: a pending google_contacts record ported from it}."""
    out = {}
    for row in somadata.sql(
        "SELECT id, source_id, status, raw FROM people_sync_records "
        "WHERE source = 'google_contacts' AND status = 'pending' AND deleted_at IS NULL "
        "AND raw LIKE '%ported_from%'"
    ):
        for apple in json.loads(row["raw"] or "{}").get("ported_from") or []:
            out[apple] = row
    return out


def _show(plan: Plan) -> None:
    print(f"PORT {plan.name} ({plan.person_id}), {len(plan.apple_ids)} Apple card(s)")
    name = plan.body["names"][0]
    print("  name: " + " / ".join(f"{k.removesuffix('Name')} {v!r}" for k, v in name.items()))
    labels = f" ({', '.join(plan.phone_labels)})" if plan.phone_labels else ""
    print(f"  phones: {len(plan.phone_labels)}{labels}")
    print(f"  emails: {len(plan.body.get('emailAddresses') or [])}")
    print(f"  birthday: {'yes' if plan.body.get('birthdays') else 'no'}")
    print(f"  photo: {_photo_status(plan.photo, plan.image)}")
    for flag in plan.flags:
        print(f"  flag: {flag}")
    for what in plan.skipped:
        print(f"  skip: {what}")


def _apply(plan: Plan, resume: dict | None) -> None:
    if resume:
        resource, record_id = resume["source_id"], resume["id"]
        print(f"  resuming {resource}: created earlier, not linked yet")
    else:
        resource = create(plan.body)
        try:
            record_id = _record_port(plan, resource)
        except Exception as exc:
            sys.exit(
                f"created {resource} for {plan.person_id} but could not record it "
                f"({type(exc).__name__}); link it with `people-sync reconcile link` after "
                "`people-sync ingest google`, never by porting again"
            )
    try:
        _edges(plan, record_id)
    except RuntimeError as exc:
        print(f"  NOT LINKED {resource}: provenance not recorded ({type(exc).__name__}); rerun")
        return
    problems = verify(plan.body, json.loads(_gog(["contacts", "raw", resource])))
    if problems:
        print(f"  VERIFY FAILED {resource}: {', '.join(problems)} differ; left pending, not linked")
        return
    print(f"  CREATED {resource}: read back and verified")
    reconcile.link(plan.person_id, record_id, False, reconcile.Ops(apply=True))
    if plan.image:
        _put_photo(plan.person_id, resource, plan.image)


def run(people: list[str], apply: bool, nickname_file=None) -> None:
    from people_sync.contact import PHONES_SQL

    rows = somadata.sql(CANDIDATES_SQL)
    if people:
        rows = [r for r in rows if r["id"] in people]
    rows = nicknames.review(rows, nickname_file)
    by_person: dict[str, list[dict]] = {}
    for row in rows:
        by_person.setdefault(row["id"], []).append(row)
    cards, books = read_cards([r["apple_id"] for r in rows])
    print(f"address books read: {', '.join(books) or 'none'}")
    resumable = _resumable() if by_person else {}
    canonical = {pid: [] for pid in by_person}
    if by_person:
        for row in somadata.sql(PHONES_SQL):
            if row["person_id"] in canonical:
                canonical[row["person_id"]].append(row)
    ported = skipped = 0
    for person_rows in by_person.values():
        plan = plan_person(person_rows, cards, books, canonical[person_rows[0]["id"]])
        if plan.skip:
            skipped += 1
            print(f"SKIP {plan.name} ({plan.person_id}): {plan.skip}")
            continue
        _show(plan)
        if plan.phone_hold or (apply and not people and (plan.phone_review or plan.assumed)):
            print("  HOLD: resolve phone evidence or apply the reviewed person with --person")
            skipped += 1
            continue
        ported += 1
        resume = next((resumable[r] for r in plan.record_ids if r in resumable), None)
        if apply:
            try:
                _apply(plan, resume)
            except GogError as exc:
                sys.exit(f"{plan.name} ({plan.person_id}): {exc}; inspect Google before rerunning")
        elif resume:
            print(
                f"  resume: {resume['source_id']} was created earlier; --apply verifies and links it"
            )
    verb = "ported" if apply else "to port"
    print(f"\n{ported} {verb}, {skipped} skipped")


def run_photos(people: list[str], apply: bool) -> None:
    """Apple card photos onto already-ported people's Google contacts that show only the
    default photo. Nothing is recorded in soma."""
    rows = somadata.sql(PORTED_SQL)
    if people:
        rows = [r for r in rows if r["id"] in people]
    by_person: dict[str, list[dict]] = {}
    for row in rows:
        by_person.setdefault(row["id"], []).append(row)
    cards, books = read_cards(list(dict.fromkeys(r["apple_id"] for r in rows)))
    print(f"address books read: {', '.join(books) or 'none'}")
    todo = present = none = unread = 0
    for person_rows in by_person.values():
        who = f"{person_rows[0]['name']} ({person_rows[0]['id']})"
        apple = set(r["apple_id"] for r in person_rows)
        found = [c for c in cards if c["apple"] in apple]
        if len(found) < len(apple):
            unread += 1
            read = ", ".join(books) or "none"
            print(
                f"SKIP {who}: {len(apple) - len(found)} of {len(apple)} Apple cards "
                f"not in the books read ({read})"
            )
            continue
        photo, image = _pick_photo(found)
        if not photo:
            none += 1
            continue
        for resource in dict.fromkeys(r["google_id"] for r in person_rows):
            try:
                has_own = own_photo(json.loads(_gog(["contacts", "raw", resource])))
            except GogError as exc:
                unread += 1
                print(f"SKIP {who} -> {resource}: {exc}")
                continue
            if has_own:
                present += 1
                print(f"SKIP {who} -> {resource}: Google already has its own photo")
                continue
            status = _photo_status(photo, image)
            print(f"PHOTO {who} -> {resource}: {status}")
            if status.startswith("yes"):
                if not apply:
                    todo += 1
                elif _put_photo(person_rows[0]["id"], resource, image):
                    todo += 1
    verb = "uploaded" if apply else "to upload"
    tail = f", {unread} unreadable" if unread else ""
    print(
        f"\n{todo} photo{'' if todo == 1 else 's'} {verb}, {present} already in Google, "
        f"{none} without an Apple photo{tail}"
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="people-sync port",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("target", choices=("google",), help="the address book to port into")
    parser.add_argument(
        "--person", action="append", default=[], help="limit to a people.id (repeatable)"
    )
    parser.add_argument(
        "--apply", action="store_true", help="create, verify and link (default: preview)"
    )
    parser.add_argument(
        "--photos-only",
        action="store_true",
        help="only copy Apple card photos to ported people whose Google contact shows "
        "the default photo",
    )
    parser.add_argument(
        "--nicknames", help="reviewed nickname decisions JSON (default: XDG config)"
    )
    args = parser.parse_args(argv)
    if args.nicknames and not args.photos_only:
        run(args.person, args.apply, args.nicknames)
    else:
        (run_photos if args.photos_only else run)(args.person, args.apply)
