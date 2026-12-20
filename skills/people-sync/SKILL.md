---
name: people-sync
description: Operate the people-sync CLI - consolidate contacts (Instagram, Facebook, Snapchat, LinkedIn, Google Contacts, Apple Contacts, WhatsApp, Venmo, Partiful, Spotify, Strava) into a soma people estate, triage the pending ledger with the user, scrape and enrich profiles through a CDP-attached Chrome, keep every input as a retained capture, and build the photo-assisted review page. Use for any `people-sync` run, contact export ingest, people triage or profile enrichment, or a changed source format.
---

# people-sync

`people-sync` is an ad hoc tool, driven by an agent with the user in the
loop. The deterministic parts - parsing exports, retaining captures,
upserting the ledger, conservative auto-matching, hashing photos, scraping a
profile page - are the CLI. Everything that needs judgment (which account is
whose, what a person's context is) is a conversation. **Nothing is
scheduled, ever.** A month of new contacts is a few hundred rows.

The installed CLI is the only thing to run; the source checkout is for
development. Soma is the estate it writes into (`soma-map` /
`soma-cli` skills for the schema and the `soma` CLI).

## Ground rules

- **The ledger is the memory.** Every record ever seen is a
  `people_sync_records` row keyed `<source>:<source_id>` with a status:
  `pending` resurfaces; `matched`, `ignored`, and `public` preserve the review decision.
  Never clear it to "start fresh".
- **Every input is retained before it is parsed.** Exports, contact pages,
  snapshots and profile visits are uploaded as immutable captures, read back,
  and only then interpreted; every row and promoted fact carries a
  provenance edge to the exact capture. A retention failure stops the run.
- **A missing or stale export skips that source; it never blocks the run.**
- **People is the contact record; Google contacts are a synced copy.** Phone
  numbers, emails and postal addresses live in `person_phones`,
  `person_emails` and `person_locations` (rows with a street), names and
  birthday on `people`. `pull google` brings Google's drift in at a review and
  `push google` keeps Google in parity (references/google-contacts.md). The ledger, captures and logs
  still never hold a contact detail: only those tables do.
- **Nothing links an account to a person without the user's word**, except
  the exact-name auto-matcher (`match`), whose links are recorded and
  reversible.
- New people receive a generated Soma person ID.

## Review authority and identity

- Resolve the user's self person through a confirmed binding. Keep the Apple
  My Card for Autofill; it is an explicit exception to the Apple inbox rule.
  Preserve its native My Card designation, typed fields and existing values.
  Canonical contact details belong in soma; a one-way self-to-Apple update
  needs a reviewed field mapping and native Autofill verification first.
- Company/organization text entered on a contact is context to interpret,
  not proof of an employer or a literal circle name. Preserve the original
  source and propose notes, existing circles, employment or explicit
  introductions separately. Ask about ambiguous facts and new circle names.
  Do not push a synthesized company value until its output format is reviewed.
- For a new note mentioning a namesake, rank candidates with recent confirmed
  interactions and current context above historical-only circles. Recency is
  a suggestion signal, never identity proof. Show the exact person IDs and
  supporting context; an old-circle person remains possible and no note is
  attached automatically just because another candidate seems more likely.


## References

Read the one that matches the task; `people-sync <command> --help` covers flags.

- [configuration.md](references/configuration.md) - environment variables and the home-manager module; read when setting up a machine or a command complains about missing config.
- [sources.md](references/sources.md) - where each export comes from, `absent` handling, Apple Photos and WhatsApp ingest, captures and `replay`; read before ingesting a new or changed source.
- [google-contacts.md](references/google-contacts.md) - contact quality rules, `port google`, `push`/`pull google`, photo review, `google-cleanup`, reviewed nicknames; read before any Google Contacts write.
- [enrichment.md](references/enrichment.md) - scraping, halts, logins, site changes, `list` commands, Partiful events, unfollow, Venmo, `promote`; read before any browser work.
- [review-page.md](references/review-page.md) - `propose` and `review` inputs and the page; read for a large same-name reconciliation.
- [quality-sweep.md](references/quality-sweep.md) - sweep queries, photo/account link review, `changes --since`; read at the end of every review.
- [comm.md](references/comm.md) - communication-history import, record fields, outbox, verification; read for any `comm` run.

## Flow

1. **Exports.** Fresh platform exports (sources.md) in a private directory outside any checkout. Sanity-check an unfamiliar shape: a count mismatch means a parser fix (TDD, synthetic fixture), never editing the export.
2. **Ingest.**

   ```bash
   people-sync ingest instagram --path <dir>
   people-sync ingest facebook  --path <your_friends.json>
   people-sync ingest snapchat  --path <friends.json>
   people-sync ingest linkedin  --path <Connections.csv>
   people-sync ingest google              # one gog call per contact, ~10 min per 1k
   people-sync ingest apple               # local AddressBook, read-only (Full Disk Access)
   people-sync ingest apple_photos
   people-sync ingest whatsapp --snapshot <metadata.sqlite> --media-dir <group-container> --self-id <own JID>
   ```

   Each prints `{"new": N, "updated": N}`; re-ingesting is safe. A complete read also reports `absent` records; go through the matched ones with the user. Add `--partial` to a path-based ingest whose file is not the whole inventory, or every record missing from it is marked `absent`.
3. **Match.** `people-sync match` auto-links only exact, unambiguous normalized names (WhatsApp never); fuzzy cases stay pending with `suggested_person_id`. Reverse a wrong link by flipping the record to `pending` and soft-deleting the account row.
4. **Triage.** `people-sync queue`, presented in batches of 10-20 with identifying context, never one message per record:
   - `reconcile link <person_id> <record_id>`, `reconcile merge <survivor> <loser>`, `reconcile create <record_id> --name ...` - dry run, then `--apply`. Lossless: conflicts land in notes, replaced names survive as `aka:` notes.
   - `new-person --name "<Full Name>"` for someone the estate never had.
   - `reconcile public <record_id> --organization|--figure|--festival <id>` for a reviewed non-personal account (owner created through `soma` first). Known friends stay people; never classify from follower counts. Public records stay public on re-import and off the unfollow list; rerun with the same owner to repair an interrupted write.
   - `reconcile ignore <record_id>` for strangers; refuses matched or public records.
   - `reconcile unknown <record_id>... [--apply]` when the user does not know who a pending record is: it stays pending but leaves the queue until its evidence changes (a new shared event, handle or tie), then returns with `resurfaced` naming what changed. Never `ignore` a "don't know".

   Pending Partiful guests appear in `queue` only with a tie (each row's `ties`): at least `--min-shared-events` shared events (default 2), or an Instagram handle a People person holds or that is in the user's Instagram records. The others stay pending; stderr reports `{"quiet_guests": N, "unknown_hidden": M}` - mention the counts, do not list them.

   Record what the user volunteers in the right table: `people.circle_ids` (ids of existing `circles` rows; `reconcile --circle` takes the exact label), birthday fields, `person_locations`, `person_employments`, `person_relations`, `people.notes`. For many same-name candidates, build the review page first.
5. **Google Contacts.** `port google` (Apple-only people), `pull google` then `push google`, then `google-cleanup`; preview first every time (google-contacts.md).
6. **Enrichment.** `scrape`, `list`, `promote` through a CDP-attached Chrome (enrichment.md). **Halts are final:** never dismiss a warning or auto-restart.
7. **Quality sweep** (quality-sweep.md).
8. **Sync and report.** Let soma's sync move rows (`soma background status`), verify a changed row on another replica, then report per-source counts, skips, matches, Google writes, photos, captures, sweep counts and open items.

## Gotchas

- A cloud-synced folder can hand a parser an empty dataless placeholder. Zero entries from a file that clearly has content means copy it locally first.
- Never hard-delete a soma row; soft delete only, or sync resurrects it.
- LinkedIn's export drops connections it cannot render; they are skipped with a warning by design.
- Every `soma sql` write costs seconds; a loop of single-row writes is a bug, not a reason to schedule.
- Never read message bodies for `comm`; the store authorizer refuses them by design.
