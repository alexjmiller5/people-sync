# Sources: exports, ingest details, captures

## Exports

Instagram, Facebook, Snapchat and LinkedIn are ingested from the platforms'
data exports; Google and Apple are read live; WhatsApp from a metadata-only
snapshot of the desktop app. Keep exports in a private directory outside any
checkout.

| Source | Where the export comes from | File |
|---|---|---|
| Instagram | Accounts Center -> Download your information -> Followers and following, JSON | a directory with `followers.json` + `following.json` |
| Facebook | same flow, Facebook profile -> Friends, JSON | `your_friends.json` |
| Snapchat | app -> Settings -> My Data -> request -> ZIP | `friends.json` (only its `Friends` list is people) |
| LinkedIn | Settings -> Data privacy -> Get a copy of your data -> full archive | `Connections.csv` |

Sanity-check any export shape you have not seen before: open it, confirm the
top-level key and per-entry fields, and compare the parsed count against the
entry count. A mismatch means a parser fix (TDD against an invented synthetic
fixture), never editing the export.

An export, and a Google or Apple read that completed, is the source's whole
inventory, so the result also carries `absent`: how many live records it no
longer lists, and the matched ones (`record_id`, `person_id`) - an unfriend,
an unfollow both ways, a deleted contact, or an Instagram rename (the record
id is the handle, so the new handle arrives as a new pending record). A known
follow flag on an absent record drops to 0, which is also what clears an
unfollowed stranger from `unfollow`; nothing else about the row changes. Go
through the matched ones with the user. A partial read reports no `absent`.

An export file that is not the whole inventory (hand-built, trimmed, or a
recent-connections-only download) must be ingested with `--partial`, for
example `people-sync ingest linkedin --path <Connections.csv> --partial`: it
upserts what the file lists and skips the absence pass, so records missing
from it are not marked `absent` and their follow flags stay as they are.

**Apple Photos** people link a person to the face cluster Photos keeps for them:
`ingest apple_photos` reads the library database read-only and records each named,
unmerged Photos person (`apple_photos:<person UUID>`, name, display name, face count,
the Contacts card Photos linked, if any). `match` links exact names like any source;
the rest is triage, and a link is a `person_accounts` row with platform
`apple_photos`. "Photos of X" is then a query of the library by that UUID (osxphotos
or Photos.sqlite faces), never stored rows, so a deleted photo simply drops out. A
Photos person merged into another leaves the next read and shows under `absent`.

**WhatsApp** takes an operator-prepared snapshot, never the live store: copy
`ChatStorage.sqlite` with its `-wal`/`-shm` to a private 0700 directory,
then extract only `ZWACHATSESSION`, `ZWAPROFILEPICTUREITEM` and
`ZWAPROFILEPUSHNAME` into a new sqlite file (`ATTACH` + `CREATE TABLE AS
SELECT`), so no message body is ever an input. `--self-id` is the account's
own JID (the app's `OwnJabberID` preference); the command refuses to guess
it. The media dir is the app's Group Container; pictures are read in place
and only from inside that root. Every active direct chat becomes a pending
record (opaque `lid-...` id, session or push name, cached picture); a phone
number saved as a name is dropped by the privacy check, so some rows arrive
nameless with only a picture. `match` never links WhatsApp. Each chat's
number is looked up in the local address book at ingest (skip with
`--no-contacts`) and the matching contacts' ledger ids are kept as
`contact_refs` on the record; the number itself is never retained. Those
pointers are what lets the proposer join a WhatsApp row to its Google contact.

### Retained captures and offline replay

```bash
people-sync capture linkedin --path <Connections.csv>   # retain only, no ingest
people-sync captures                                     # list + verify the local cache against the file service
people-sync replay --input <capture.json> --output <proposal.json> [--compare <previous.json>]
```

`replay` is proposal-only: after a parser fix, replay the retained capture
and diff the proposal against the ledger/cache, then apply through the
normal ingest or reconcile path. A value the privacy filter refuses is
recorded as an exclusion, never bypassed. A capture that retained only
extracted fields cannot reconstruct what was never retained; say so.
