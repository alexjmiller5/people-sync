"""CLI entrypoint: uv run python -m people_sync <cmd>."""

import argparse
import difflib
import hashlib
import json
import os
import re
import sys
from uuid import uuid4
from datetime import date
from pathlib import Path

import structlog

from people_sync import (
    apple_photos,
    captures,
    changes,
    comm,
    contact,
    google_cleanup,
    ledger,
    match,
    photo_review,
    photos,
    pick,
    port,
    propose,
    push,
    reconcile,
    replay,
    review,
    somadata,
    sources,
    unfollow,
    venmo_payments,
    whatsapp,
)
from people_sync.scrape import cdp
from people_sync.scrape import login as scrape_login
from people_sync.scrape import run as scrape_run
from people_sync.scrape.pace import DEFAULT_STATE_PATH
from people_sync.scrape.profile import ExtractError

log = structlog.get_logger(__name__)

QUEUE_QUERY = """
    SELECT c.id, c.source, c.handle, c.name,
           c.suggested_person_id, p.name AS suggested_name
    FROM people_sync_records c
    LEFT JOIN people p ON p.id = c.suggested_person_id
    WHERE c.status = 'pending'
    ORDER BY c.suggested_person_id IS NULL, c.id
"""

# Looked up as module attributes at call time (not bound at import time) so
# tests can mock.patch the underlying parser/source functions.
_PARSE_WITH_PATH = ("facebook", "snapchat", "linkedin")
_FETCH_NO_PATH = ("google", "apple")


def cmd_capture(args: argparse.Namespace) -> None:
    try:
        capture = captures.capture_export(args.source, args.path)
        key = captures.retain(capture, state_dir=args.state_dir)
    except Exception:
        sys.exit("capture failed; input or retention could not be verified")
    print(json.dumps({"key": key, "capture_id": capture["capture_id"]}))


def cmd_captures(args: argparse.Namespace) -> None:
    entries = []
    directory = captures.state_directory(args.state_dir) / "captures"
    for path in sorted(directory.glob("*.json")):
        try:
            c = json.loads(path.read_bytes())
            captures.validate(c)
            entries.append(
                {
                    key: c[key]
                    for key in (
                        "capture_id",
                        "source",
                        "kind",
                        "record_id",
                        "captured_at",
                        "payload_sha256",
                    )
                }
                | {"verification": "payload-checksum"}
            )
        except Exception:
            entries.append(
                {"verification": "invalid"}
                | ({"file_id": path.stem} if re.fullmatch(r"[0-9a-f]{32}", path.stem) else {})
            )
    print(json.dumps({"captures": entries}))


def cmd_observations(args: argparse.Namespace) -> None:
    from people_sync import observations

    paths = (
        [Path(args.input)]
        if args.input
        else sorted((captures.state_directory(args.state_dir) / "captures").glob("*.json"))
    )
    inputs, failed = [], []
    if not paths:
        failed.append({"reason": "no-captures"})
    for ordinal, path in enumerate(paths):
        try:
            c = json.loads(path.read_bytes())
            if isinstance(c, dict) and "schema_version" not in c:
                failed.append({"input_ordinal": ordinal, "reason": "legacy-unverified"})
                continue
            captures.validate(c)
            inputs.append(c)
        except Exception:
            failed.append({"input_ordinal": ordinal, "reason": "invalid-input"})
    try:
        report = observations.index(inputs, apply=args.apply)
    except Exception:
        sys.exit("observation indexing failed; check the catalog and existing observation rows")
    report["failed_inputs"] = failed
    print(json.dumps(report))
    if failed or report["failed"]:
        raise SystemExit(1)


def cmd_replay(args: argparse.Namespace) -> None:
    try:
        original = Path(args.input).read_bytes()
        c = json.loads(original)
        # Old archive objects carried no source metadata. Recover only an explicit
        # source namespace from their retained path, never guess from profile fields.
        if isinstance(c, dict) and "schema_version" not in c and not c.get("source"):
            parts = Path(args.input).parts
            for i, part in enumerate(parts[:-1]):
                if part == "profiles" and parts[i + 1] in replay.PROFILE_SOURCES:
                    c = {**c, "source": parts[i + 1]}
                    break
        result = replay.replay_capture(c)
        if isinstance(c, dict) and "schema_version" not in c:
            result["input_sha256"] = hashlib.sha256(original).hexdigest()
        if args.compare:
            before = json.loads(Path(args.compare).read_bytes())
            a, b = replay.normalized(before), replay.normalized(result)
            result["comparison"] = {
                "changed": a != b,
                "diff": "\n".join(
                    difflib.unified_diff(
                        json.dumps(a, ensure_ascii=False, sort_keys=True, indent=2).splitlines(),
                        json.dumps(b, ensure_ascii=False, sort_keys=True, indent=2).splitlines(),
                        fromfile="previous",
                        tofile="current",
                        lineterm="",
                    )
                ),
            }
        if args.output:
            captures.write_private(args.output, captures.encode(result))
    except Exception:
        sys.exit("replay failed; local input or output is invalid")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if result["status"] != "ok":
        sys.exit(1)


def cmd_ingest(args: argparse.Namespace) -> None:
    if args.source == "venmo-payments":
        print(json.dumps(venmo_payments.run()))
        return
    try:
        if args.source == "whatsapp":
            report = whatsapp.ingest(
                args.snapshot,
                args.media_dir,
                self_id=args.self_id,
                state_dir=args.state_dir,
                contacts=None if args.no_contacts else whatsapp.contact_lookup(),
            )
            print(json.dumps(report))
            return
        if args.source == "apple_photos":
            records, complete = apple_photos.fetch(args.library)
        elif args.source in captures.EXPORT_SOURCES:
            records = sources.retained_records(captures.capture_export(args.source, args.path))
            # an export is the whole friends/followers inventory unless marked partial
            complete = not args.partial
        else:
            records, complete = getattr(sources, f"fetch_{args.source}")()
    except Exception:
        sys.exit("ingest failed; input, retention or replay could not be verified")
    print(json.dumps(ledger.upsert(records, complete=complete)))


def cmd_changes(args: argparse.Namespace) -> None:
    print(json.dumps(changes.run(args.since), ensure_ascii=False))


def cmd_match(args: argparse.Namespace) -> None:
    print(json.dumps(match.run_match()))


def cmd_queue(args: argparse.Namespace) -> None:
    from people_sync import triage

    rows, counts = triage.queue(somadata.sql(QUEUE_QUERY), args.min_shared_events)
    print(json.dumps(rows))
    print(json.dumps(counts), file=sys.stderr)


def cmd_new_person(args: argparse.Namespace) -> None:
    person_id = uuid4().hex
    somadata.insert("people", [{"id": person_id, "name": args.name}])
    print(person_id)


def _require_file_token() -> None:
    """Validate file service configuration before opening the source page."""
    for name in ("SOMA_HUB_TOKEN", "SOMA_HUB_URL"):
        if not os.environ.get(name):
            sys.exit(f"{name} is not set - profile pictures cannot be stored")


def cmd_scrape(args: argparse.Namespace) -> None:
    _require_file_token()
    result = scrape_run.scrape(
        args.platform,
        max_n=args.max,
        state_path=args.state,
        endpoint=args.endpoint,
        data_dir=args.data_dir,
        approve_command=args.approve_command,
        **({"targets": args.target} if args.target else {}),
        **({"record_id": args.record_id} if args.record_id is not None else {}),
    )
    print(json.dumps(result))


def cmd_login(args: argparse.Namespace) -> None:
    try:
        result = scrape_login.login(
            args.platform,
            endpoint=args.endpoint,
            data_dir=args.data_dir,
            approve_command=args.approve_command,
        )
    except scrape_login.LoginError as e:
        sys.exit(str(e))
    print(json.dumps(result))
    if result["status"] == "halted":
        sys.exit(1)


def cmd_list(args: argparse.Namespace) -> None:
    """Capture a platform's friend/connection list from the logged-in browser:
    facebook gives the ledger's name-only records their handles; partiful
    clicks through every mutual and writes ledger + profile rows."""
    from people_sync.scrape.cdp import Browser

    _require_file_token()
    browser = Browser.connect(
        endpoint=args.endpoint, data_dir=args.data_dir, approve_command=args.approve_command
    )
    try:
        if args.platform == "facebook":
            from people_sync.scrape import facebook

            entries = facebook.list_friends(browser)
            records = somadata.sql(
                "SELECT id, name, handle FROM people_sync_records "
                "WHERE source = 'facebook' AND deleted_at IS NULL"
            )
            # Recheck the same unique-name proposal for already assigned handles
            # so a failed evidence write can be repaired without changing a handle.
            proposals = facebook.assign_handles(entries, [{**r, "handle": None} for r in records])
            by_id = {r["id"]: r for r in records}
            updates = []
            for u in proposals:
                prior = by_id[u["id"]].get("handle")
                if prior and prior != u["handle"]:
                    continue
                if not prior:
                    somadata.sql(
                        f"UPDATE people_sync_records SET handle = {somadata.sq(u['handle'])} "
                        f"WHERE id = {somadata.sq(u['id'])} AND deleted_at IS NULL"
                    )
                    updates.append(u)
                ledger.imported_from(
                    "people_sync_records", u["id"], u.get("capture_key"), u.get("capture_refs", ())
                )
            print(
                json.dumps(
                    {
                        "entries": len(entries),
                        "assigned": len(updates),
                        "unmatched_records": sum(1 for r in records if not r.get("handle"))
                        - len(updates),
                    }
                )
            )
        elif args.platform == "strava":
            from people_sync.scrape import strava

            entries = strava.list_athletes(browser)
            print(json.dumps({"entries": len(entries), **strava.ingest_entries(entries)}))
        elif args.platform == "spotify":
            from people_sync.scrape import spotify

            entries = spotify.list_users(browser)
            print(json.dumps({"entries": len(entries), **spotify.ingest_entries(entries)}))
        elif args.platform == "partiful-events":
            from people_sync.scrape import partiful

            events, _ = partiful.harvest_events(browser)
            chosen, already = partiful.choose_events(
                events,
                set() if args.refresh else partiful.retained_event_ids(),
                wanted=set(args.event_id or []),
                since=args.since,
                refresh=args.refresh,
            )
            result = {"listed": len(events), "already_retained": len(already), "events": []}
            for event in chosen:
                walked, error = [], None
                try:
                    for item in partiful.harvest_event_guests(browser, event["id"]):
                        walked.append(item)
                except ExtractError as e:
                    # A hidden guest list (ticketed / public events) or a page that
                    # never rendered: record it and walk the next event. Guests
                    # walked before the failure are still ingested.
                    error = str(e)
                    log.warning(
                        "event skipped", platform="partiful", index=event["id"], reason=error
                    )
                else:
                    log.info(
                        "event walked",
                        platform="partiful",
                        index=len(result["events"]),
                        reason=event["id"],
                    )
                records = []
                if walked:
                    header = walked[0][0]
                    guests = [(guest, ref) for _, guest, ref in walked]
                    records = partiful.ingest_guests(header, event, guests)
                row = {k: event.get(k) for k in ("id", "title", "date", "status")}
                row.update(guests=len(walked), records=len(records))
                if error:
                    row["error"] = error
                result["events"].append(row)
            result["guests"] = sum(e["guests"] for e in result["events"])
            result["records"] = sum(e["records"] for e in result["events"])
            result["failed"] = sum(1 for e in result["events"] if "error" in e)
            print(json.dumps(result))
            return
        else:
            from people_sync.scrape import partiful

            done = failed = 0
            for index, total, entry in partiful.harvest(browser, start=args.start, limit=args.max):
                if partiful.ingest_entry(entry, browser, index):
                    done += 1
                else:
                    failed += 1
                    scrape_run.log.warning(
                        "mutual failed", platform="partiful", index=index, reason=entry.get("error")
                    )
                if (index + 1) % 25 == 0:
                    scrape_run.log.info(
                        "harvest progress", platform="partiful", index=index, total=total
                    )
            print(json.dumps({"done": done, "failed": failed}))
    finally:
        browser.close()


def cmd_promote(args: argparse.Namespace) -> None:
    from people_sync import promote

    if args.promote_command == "resolve":
        try:
            result = promote.resolve(
                args.keep,
                record=args.record,
                fields=args.field,
                platforms=args.platform or promote.PLATFORMS,
                apply_writes=args.apply,
            )
        except ValueError as e:
            sys.exit(str(e))
        print(json.dumps(result))
        return
    print(
        json.dumps(
            promote.run(
                apply_writes=args.apply,
                platforms=args.platform or promote.PLATFORMS,
                kinds=args.kind,
            )
        )
    )


def cmd_photos_store(args: argparse.Namespace) -> None:
    with open(args.file, "rb") as f:
        image = f.read()
    ext = os.path.splitext(args.file)[1].lstrip(".").lower()
    result = photos.store_photo(args.person, args.platform, image, ext)
    print(result if result else "duplicate")


def cmd_photos_rekey(args: argparse.Namespace) -> None:
    print(json.dumps(photos.rekey(apply_writes=args.apply), indent=2))


def _add_browser_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--endpoint",
        default=None,
        help="CDP host:port to drive instead of Chrome's default data dir",
    )
    parser.add_argument(
        "--data-dir", default=None, help="Chrome data dir to read DevToolsActivePort from"
    )
    parser.add_argument(
        "--approve-command",
        default=None,
        help=(
            "command that approves the browser's remote-debugging prompt on hosts that "
            f"show one (default: ${cdp.CDP_APPROVE_COMMAND_ENV}); ignored with --endpoint"
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="people_sync")
    sub = parser.add_subparsers(dest="command", required=True)

    capture_p = sub.add_parser("capture", help="retain a privacy-filtered export without ingesting")
    capture_p.add_argument("source", choices=captures.EXPORT_SOURCES)
    capture_p.add_argument("--path", required=True, help="file, or directory for Instagram")
    capture_p.add_argument("--state-dir", help="private local state root (default: XDG state)")
    capture_p.set_defaults(func=cmd_capture)

    captures_p = sub.add_parser(
        "captures", help="inventory local captures and verify their checksums"
    )
    captures_p.add_argument("--state-dir")
    captures_p.add_argument(
        "--verify", action="store_true", help="explicit verification (always on)"
    )
    captures_p.set_defaults(func=cmd_captures)

    observations_p = sub.add_parser(
        "observations", help="preview or index immutable entries from retained source captures"
    )
    observation_input = observations_p.add_mutually_exclusive_group()
    observation_input.add_argument("--input", help="one validated capture file")
    observation_input.add_argument("--state-dir", help="private capture state root (default: XDG)")
    observations_p.add_argument(
        "--apply", action="store_true", help="verify retained files and insert missing observations"
    )
    observations_p.set_defaults(func=cmd_observations)

    replay_p = sub.add_parser("replay", help="parse retained input offline into a proposal")
    replay_p.add_argument("--input", required=True)
    replay_p.add_argument("--compare", help="previous replay proposal JSON")
    replay_p.add_argument("--output", help="private proposal file outside source control")
    replay_p.set_defaults(func=cmd_replay)

    ingest = sub.add_parser("ingest", help="parse an export or fetch a source into the ledger")
    ingest_sub = ingest.add_subparsers(dest="source", required=True)
    for name in ("instagram", *_PARSE_WITH_PATH):
        p = ingest_sub.add_parser(name)
        p.add_argument("--path", required=True, help="export file, or export dir for instagram")
        p.add_argument(
            "--partial",
            action="store_true",
            help="the file is not the whole inventory (hand-built or trimmed): skip the "
            "absence pass, so records missing from it are not marked absent",
        )
        p.set_defaults(func=cmd_ingest)
    for name in _FETCH_NO_PATH:
        p = ingest_sub.add_parser(name)
        p.set_defaults(func=cmd_ingest)
    ap = ingest_sub.add_parser(
        "apple_photos", help="named Photos people (metadata only), read-only"
    )
    ap.add_argument(
        "--library", help="the .photoslibrary (default: $PEOPLE_SYNC_PHOTOS_LIBRARY or ~/Pictures)"
    )
    ap.set_defaults(func=cmd_ingest)
    vp = ingest_sub.add_parser(
        "venmo-payments", help="link soma's Venmo payments to counterparty records"
    )
    vp.set_defaults(func=cmd_ingest)
    wa = ingest_sub.add_parser("whatsapp", help="operator-supplied metadata snapshot, read-only")
    wa.add_argument("--snapshot", required=True, help="WAL-consistent metadata-only sqlite copy")
    wa.add_argument("--media-dir", required=True, help="root holding the cached profile pictures")
    wa.add_argument("--self-id", required=True, help="the account's own native JID (excluded)")
    wa.add_argument("--state-dir", help="private local state root (default: XDG state)")
    wa.add_argument(
        "--no-contacts",
        action="store_true",
        help="skip the local address-book lookup that cross-references each chat's number",
    )
    wa.set_defaults(func=cmd_ingest)

    match_p = sub.add_parser("match", help="auto-link pending ledger records to people")
    match_p.set_defaults(func=cmd_match)

    changes_p = sub.add_parser(
        "changes", help="what changed on accounts already linked to a person (read-only)"
    )
    changes_p.add_argument("--since", help="ISO date or timestamp (default: all history)")
    changes_p.set_defaults(func=cmd_changes)

    queue_p = sub.add_parser("queue", help="list pending ledger records for triage")
    queue_p.add_argument(
        "--min-shared-events",
        type=int,
        default=2,
        help="a pending Partiful guest without another tie surfaces from this many shared "
        "events (default 2); the rest are counted as quiet guests on stderr",
    )
    queue_p.set_defaults(func=cmd_queue)

    new_person = sub.add_parser("new-person", help="create a Soma people row")
    new_person.add_argument("--name", required=True)
    new_person.set_defaults(func=cmd_new_person)

    scrape_p = sub.add_parser("scrape", help="scrape a platform's pending/matched profiles")
    scrape_p.add_argument("platform")
    scrape_p.add_argument("--max", type=int, default=None)
    scrape_p.add_argument(
        "--record-id", help="recapture exactly one pending/matched record, even if fresh"
    )
    scrape_p.add_argument("--state", default=DEFAULT_STATE_PATH)
    scrape_p.add_argument(
        "--target",
        action="append",
        help="caller-owned CDP tab ID; repeat up to ten times for a coordinated run",
    )
    _add_browser_options(scrape_p)
    scrape_p.set_defaults(func=cmd_scrape)

    login_p = sub.add_parser(
        "login", help="sign this platform's Chrome profile in (idempotent, halts on anything odd)"
    )
    login_p.add_argument("platform")
    _add_browser_options(login_p)
    login_p.set_defaults(func=cmd_login)

    list_p = sub.add_parser(
        "list", help="capture a platform's friends list and give name-only records their handles"
    )
    list_p.add_argument(
        "platform", choices=["facebook", "partiful", "partiful-events", "strava", "spotify"]
    )
    list_p.add_argument(
        "--event-id",
        action="append",
        help="partiful-events: only these event ids, walked even if already retained "
        "(default: every past event went/hosted whose guest list is not retained yet)",
    )
    list_p.add_argument(
        "--refresh",
        action="store_true",
        help="partiful-events: walk already-retained guest lists again",
    )
    list_p.add_argument(
        "--since",
        type=date.fromisoformat,
        help="partiful-events: only events on or after this date (YYYY-MM-DD)",
    )
    list_p.add_argument("--start", type=int, default=0, help="partiful: first row index")
    list_p.add_argument("--max", type=int, default=None, help="partiful: rows to process")
    _add_browser_options(list_p)
    list_p.set_defaults(func=cmd_list)

    promote_p = sub.add_parser(
        "promote",
        help="write scraped facts (city, job, birthday, photo) onto matched people, with provenance",
    )
    promote_p.add_argument(
        "--apply", action="store_true", help="write (default: print the plan only)"
    )
    promote_p.add_argument("--platform", action="append", help="limit to a platform (repeatable)")
    promote_p.add_argument(
        "--kind",
        action="append",
        choices=("location", "employment", "birthday", "birthday_month", "photo", "event"),
        help="limit to a fact kind (repeatable); conflicts are always listed",
    )
    promote_p.set_defaults(func=cmd_promote, promote_command=None)
    promote_sub = promote_p.add_subparsers(dest="promote_command")
    resolve_p = promote_sub.add_parser(
        "resolve",
        help="decide listed conflicts: keep the People value (remembered until the source "
        "value changes) or take the source value (old one kept as history)",
    )
    resolve_p.add_argument("--keep", required=True, choices=("soma", "source"))
    resolve_p.add_argument("--record", help="only this record's conflicts (required for birthdays)")
    resolve_p.add_argument(
        "--field",
        "--kind",
        dest="field",
        action="append",
        choices=("city", "company", "birthday"),
        help="only conflicts on this field (repeatable)",
    )
    resolve_p.add_argument("--platform", action="append", help="limit to a platform (repeatable)")
    resolve_p.add_argument("--apply", action="store_true", help="write (default: print only)")

    for name, (target, help_text) in DELEGATES.items():
        sub.add_parser(name, help=help_text, add_help=False)

    photos_p = sub.add_parser("photos", help="profile-photo storage")
    photos_sub = photos_p.add_subparsers(dest="photos_command", required=True)
    store = photos_sub.add_parser("store", help="store a scraped profile photo")
    store.add_argument("--person", required=True)
    store.add_argument("--platform", required=True)
    store.add_argument("--file", required=True)
    store.set_defaults(func=cmd_photos_store)
    photos_sub.add_parser(
        "pick", help="give people a contact picture by source order (dry run)", add_help=False
    )
    review = photos_sub.add_parser("review", help="preview Google contact photo changes")
    review.add_argument("--person", action="append", required=True, help="limit to a People ID")
    review.add_argument("--accept", type=Path, help="record the reviewed preview locally")
    review.set_defaults(func=photo_review.run)
    rekey = photos_sub.add_parser(
        "rekey", help="move stored photos whose key a client cannot request (dry run)"
    )
    rekey.add_argument("--apply", action="store_true", help="copy, verify and repoint")
    rekey.set_defaults(func=cmd_photos_rekey)

    return parser


# Operator tools with their own argparse surface: their argv is handed over
# whole (argparse's REMAINDER cannot carry a leading `--help`).
DELEGATES = {
    "reconcile": (reconcile.main, "triage moves: link / merge / create (dry run by default)"),
    "comm": (comm.main, "communication history as metadata: import, refresh, coverage"),
    "google-cleanup": (google_cleanup.cli, "clear Google labels/org fields already consolidated"),
    "port": (port.main, "port google: Apple-only people into Google contacts (dry run by default)"),
    "pull": (contact.main, "pull google: compare linked Google contacts with soma (dry run)"),
    "push": (push.main, "push google: People's company and contact photo onto Google contacts"),
    "review": (review.main, "render a private photo-assisted review page"),
    "propose": (propose.main, "propose identity clusters for the review page"),
    "whatsapp-links": (whatsapp.cli_links, "deep links to WhatsApp chats for the review page"),
    "unfollow": (unfollow.main, "ignored accounts still followed: the unfollow to-do list"),
}


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:2] == ["photos", "pick"]:
        pick.main(argv[2:])
        return
    if argv and argv[0] in DELEGATES:
        DELEGATES[argv[0]][0](argv[1:])
        return
    args = build_parser().parse_args(argv)
    args.func(args)
