# AGENTS.md

Python CLI that consolidates contact sources (Instagram, Facebook, Snapchat,
LinkedIn, Google Contacts, Apple Contacts) into the soma people estate.
No daemon, no cron: it is run ad hoc, roughly monthly, by an agent working
through the `people-review` skill. That skill is the runbook (procedures,
triage, sweeps); this file is how to work on the code.

`observations.py` indexes validated retained captures into the optional
operator-owned `people_sync_observations` table. Its identity is capture key,
scope and original entry ordinal, never display name or resolved person. Null
entry ordinals preserve scope coverage. Preview is offline; apply verifies exact
retained envelope bytes, inserts only missing rows, preserves tombstones and
repairs provenance. Keep source payloads in their retained files and the shared
latest-profile cache unchanged. The README describes the catalog contract;
product code never creates user tables or installs a schedule.

## Layout

```
src/people_sync/
  cli.py           argparse surface: ingest / match / queue / changes / new-person / scrape /
                   login / photos store / photos rekey
  somadata.py      the ONLY soma write path (shells out to the `soma` CLI)
  ledger.py        people_sync_records upserts, keyed <source>:<source_id>
  parsers.py       instagram / facebook / snapchat / linkedin export parsers
  sources.py       google (via google.py) and apple (local AddressBook sqlite) ingests
  google.py        dedicated Google Contacts command routing; all Google calls use this
  match.py         conservative auto-linker
  changes.py       read-only report of changed values on matched records (history)
  photos.py        Soma profile-photo storage, sha256-deduped, plus per-platform fetchers
  notion_people.py new person ids: a Notion stub page when configured, else local
  scrape/          CDP harness (cdp.py), human pacing (pace.py), the scrape loop
                   (run.py), per-platform extractors, and the login flow
                   (login.py) with its selector table (login_specs.py)
tests/             pytest, synthetic fixtures only
  reconcile.py     triage link/merge/create (`people-sync reconcile`)
  google_cleanup.py Google write-back cleanup (`people-sync google-cleanup`)
  port.py          Apple-only people into Google contacts (`people-sync port google`)
  push.py          People's company + contact photo onto linked Google contacts (`push google`)
  pick.py          default contact pictures by source order (`photos pick`)
  photo_review.py  read-only Google photo drift and reviewed local baselines
  contact.py       contact fields People owns: `pull google` drift + review marks; push's `contact` field
  review.py + review.html  the private review page (`people-sync review`)
  whatsapp.py      metadata-snapshot ingest
  apple_photos.py  named Apple Photos people into the ledger (`ingest apple_photos`)
  venmo_payments.py links txns_venmo payments to counterparty ledger records
  comm.py          communication-history metadata: store adapters, streams, summaries (`people-sync comm`)
skills/people-sync/ the generic agent runbook, shipped with the package
docs/superpowers/  design spec and plan
data/              contact exports, gitignored, never committed
flake.nix          packages.default (the CLI)
```

## Installing on a Mac

`flake.nix` also exports `homeModules.default` (`programs.people-sync`): it
installs the CLI wrapped with the operator's settings (CDP endpoint,
credential/code commands) and exposes
`skills/people-sync` at `$XDG_DATA_HOME/people-sync/skills/people-sync`. Those
settings are the only things a user's config supplies; anything else an
operator has to hand-write in their config is a missing option here. The
Notion People data-source id and the People-related databases are user facts
and live in the optional `people-sync/notion.json` config. Explicit environment
values `PEOPLE_SYNC_NOTION_PEOPLE_DS` / `PEOPLE_SYNC_NOTION_RELATIONS` override it.

`flake.nix` exposes `packages.<system>.default`: the `people-sync` CLI,
built with plain `buildPythonApplication` (all three runtime deps ship as
nixpkgs `python313Packages`, so no uv2nix machinery is needed). A host
flake adds it to its packages; the operator's shell supplies the
environment the browser-driving commands read (see "Browser and login
configuration" in the README): `PEOPLE_SYNC_ENDPOINT` for the Chrome to
attach to, and the credential / code commands for `login`.

There is deliberately no daemon, launchd agent, or schedule in this repo:
scraping is ad hoc, driven by an agent with a person in the loop (the
`people-review` skill), because every run needs judgment - which account is
whose, and what to do when a site changes its markup. Do not add a
scheduler.

`nix build .#default` and `nix flake check` both need to stay clean.

## Extractors

Venmo reads only selected fields of `pageProps.otherUser` on personal profiles.
Never archive the whole Next.js state or capture its network responses: those
also contain credentials and payment data. `currentUser` describes the signed-in
operator, not the person being visited. The social-data export can omit friends
entirely; neither payment activity nor a displayed friend count is an inventory.

One module per platform under `scrape/` with the same surface, driven by
`scrape/run.py`: `URL` (`{handle}` template), `CAPTURE` (response URL
patterns to keep while the page loads), optional `READY_JS` (a predicate
the loop waits for before extracting - client-rendered profiles paint after
the load event), `EXTRACTOR_JS` (an IIFE returning JSON, or
`{error: "<sentinel>"}` when the page is not a profile), and
`parse(eval_result, captured) -> Profile`. Every `*_JS` string is
syntax-checked in node by `tests/test_dom_js.py`, and every extractor is
unit-tested against a synthetic fixture in the shape its JS returns.
Failed records stay pending and are simply retried next pass.

Instagram adds `capture_ready(captured, handle)` alongside `READY_JS`:
navigation returns once both its rendered header and matching profile response
are ready. Unrelated users in captured responses must never satisfy readiness
or supply another profile's fields. Missing profile JSON gets a bounded wait
and the existing complete-header fallback, not an empty cached profile.
Display names prefer the matching structured profile; the shared parser rejects
header counts and action labels so live scraping and retained replay agree.

Repeat `scrape --target` up to ten times for a coordinated queue. One process
selects records once, staggers starts, reserves attempts atomically in `Pacer`,
and serializes writes through the existing CLI path. There is no default daily
cap; all tabs share full periodic breaks. A per-platform run lock prevents competing
invocations. A source block or warning sets one shared stop event, stops tab
loading, and leaves unfinished records pending. Do not use independent scraper
processes as a substitute for this queue. No scheduled resume or automatic retry.
`scrape --record-id ID` selects exactly one pending/matched, nondeleted record
from the requested source, bypassing only staleness. Invalid selections fail
before connecting to the browser; the default queue is unchanged.

Sources whose export lacks profile links get a `list` command (`facebook`:
the friends page gives name-only records a handle by unique exact name;
`partiful`: the mutuals page routes each row to `/u/<uid>` only on click,
so the list is walked click-by-click and profiles are written as it goes;
`strava`: followers + following of the signed-in athlete; `spotify`: followers
and followed users, excluding artist pages and checking the displayed totals). Partiful
records match a person only through the Instagram handle on their profile
(`match.py`), never by name. A Partiful profile's header
(`[class^=SharedUserProfile_topSection]`, also the retained DOM region) holds
the "<Month> birthday" line (trailed by " ·" when a join date follows) and the
socials row; the birthday is read from the
header only, since event titles below it look the same, and every listed
network (Instagram, Snapchat, TikTok, LinkedIn, Twitter) is kept as a typed
`<network>-id` field and a link. `READY_JS` waits for the header and the events
grid in both the scrape loop and the mutuals harvest: a first-paint read had
neither. `promote` reports listed Instagram/Snapchat/LinkedIn accounts the
person lacks under `accounts` and never writes them. `partiful-events` walks the user's past events
(`harvest_events`, scope `events`) and each guest list (`harvest_event_guests`,
scope `event_guests`: a guest-view list is click-walked row by row to `/u/<uid>`;
the host view's "Manage Guests" list carries each guest's uid in its React
list data, read once, no visits); `ingest_guest`
merges the event into the record's `raw.events` (id, title, starts_at, role,
capture_key) without touching its other fields, and `promote.event_ops` writes
`person_events` rows for matched records with `evidence_of` edges to that
capture. Guest sections come from the dialog's counts (`assign_sections`),
not per-row labels. By default `list partiful-events` skips an event whose
guest list was already retained: `retained_event_ids` reads the event ids
landed in partiful records' `raw.events` (each carrying its capture key), which
syncs across machines, unlike the local capture cache. `--refresh` re-walks
them, an explicit `--event-id` is always walked, and `--since` drops events
dated before it. The events page shows no year; `event_dates` infers each from
the newest-first order and the weekday. An event that failed mid-walk keeps the
guests already landed and is reported with its `error`; re-walk it by id.
The mutual-list importer archives the original
profile extractor result and mutual-row context before parsing or navigating
back, and passes its file key to `upsert_profile` without uploading it again.
An archive failure halts the import and leaves the existing ledger/cache intact.

List collectors retain incremental `list-input-v1` observations through
`snapshot.retain_list` before deduplication, artist/self filtering or writes.
Each immutable capture records its source scope, selector, observation ordinal,
original entry ordinals, observed total, exclusions and complete/truncated status.
Empty terminal observations carry fixed termination reasons. Facebook's scroll
stopping heuristic, Strava's single rendered page per direction and Partiful's
rendered row count do not prove full inventory coverage. Strava emits `None`
for unobserved follow directions. Spotify marks a scope complete only when its
unique observed count equals the displayed total; unknown totals remain partial.
All list commands validate file-service configuration before opening a browser.
Partiful's `ROW_JS` is passive: ID assignment and scrolling happen through
`ROW_PREPARE_JS` only after verified row retention. If scrolling replaces or
changes the row, acquisition halts before clicking. Spotify's typed list-ID
boundary preserves percent-encoded `#` for row and owner path segments; source
IDs decode and handles re-encode. General profile/text/URL checks remain strict.

List entries and Facebook handle proposals carry `capture_refs`, with
`capture_key`, `scope`, `ordinal` and `entry_ordinal` for every retained occurrence.
`Record.capture_refs` is an optional in-memory tuple of these references; the
existing `capture_key` is also in-memory only. Partiful keeps the profile key in
`capture_key` and mutual-row references separately. Neither field enters ledger
columns or `raw`. Multiple observations keep all references. Replay preserves
metadata in full proposals but excludes both fields from normalized record-value
comparisons. Pure list replay explicitly reports unsupported inventory
reconstruction; retained scoped rows remain available as evidence.

`scrape/snapshot.py` owns the profile-input-v1 privacy boundary shared by
ordinary/coordinated scrapes and Partiful mutual profiles. `collect` reads only
declared profile regions before field extraction and returns an ordered safe
DOM tree with selector, exclusions and success/partial status. There is no
body/main fallback. Venmo never collects DOM or responses, only selected
`otherUser` fields. List-page acquisition is separate.

`prepare` filters extractor fields, context and matching source API profiles;
the exact resulting payload supplies both `photos.archive_profile` and parsing.
Only declared typed identities/counts/dates bypass free-text contact detection.
Canonical identity URLs have source-specific hosts/paths and no userinfo,
queries or fragments; all other URLs retain the strict generic privacy check.
Unknown and unsafe values carry fixed exclusion labels. Exact `raw_eval` strings
survive only when filtering leaves them intact, including no duplicate keys.
Malformed structured input without a provable boundary is excluded explicitly.
Legacy capture replay remains compatible, including Venmo REST field names;
`date_joined` is never a birthday.

`photos.archive_profile` uses unique versioned capture keys and upload/read-back
verification before parsing, avatar fetches or cache writes. Profile-input
envelopes revalidate their payload and declared policy. Failed parses keep their
files; unavailable placeholders link to them. Already received permitted API
input and collected DOM survive later failures with explicit failure metadata.
Archive failure stops the run, including the coordinated queue. Unreceived
responses and process death before retention remain outside this guarantee.
Avatar keys name the record by `photos.record_key`: the record id slugged to
`[a-z0-9_-]` (`facebook:profile.php?id=1` -> `facebook_id_1`; nothing left -> its
full SHA256), so every stored key is a plain path a client can request. A prior
key failing `photos.safe_key` (URL syntax, quotes, escapes) never satisfies the
same-image reuse shortcut. `photos rekey` copies a live legacy object to its safe
key (sha256 verified before and after), then repoints `person_photos.r2_key` and
`people_sync_profiles.avatar_r2_key` with `evidence_of` edges; retained objects are
never renamed or deleted.
Signed avatar URLs use a separate transient acquisition handoff after verified
retention; they never enter the retained payload, parsed Profile or persisted
rows. Ordinary/coordinated storage consumes that handoff; Partiful harvest
passes `_avatar_url` only until ingest pops it. Existing direct/page fetch,
deduplication and block status handling apply; HTTP error details omit signed
URLs. Facebook ledger IDs follow the export's normalized-name contract (including
Unicode/apostrophes), independently of profile handles and safe storage keys.

## WhatsApp snapshot evidence

`people-sync ingest whatsapp --snapshot PATH --media-dir PATH --self-id JID` reads
an operator-prepared, WAL-consistent metadata-only copy of the desktop app's
store (`whatsapp.py`): chat sessions, push names and cached-picture metadata,
never message bodies, opened `mode=ro&immutable=1`. Only active direct chats
become evidence; self (by the explicit native JID), group, status, broadcast and
community rows are counted under `excluded`. Identity is the native opaque
`@lid`; a phone-only chat gets a random id from the 0600 `whatsapp-ids.json`
map in the state dir, so phone-form JIDs and media paths (which embed numbers)
never enter a capture. Names go through the shared export value check, so a
number saved as a name is excluded, not retained. Pictures are read only from
inside the media root (traversal and symlink escapes are refused unread),
signature-checked, and embedded in the `contacts` capture so it replays offline;
the capture and every picture are retained before any estate write. Records stay
`pending`: `match.py` skips the source entirely, and there is no profile URL
(none exists for a native chat, and usernames are not in this schema). At
ingest each phone-form JID's digits are looked up in the local address book
(`sources.phone_index`, joined to Google records through the CardDAV external
id, `sources.google_contact_ids`); the matching contacts' ledger ids are kept
as `contact_refs` (typed `contact-ref`, optional in older captures) and the
number is used in memory only. `--no-contacts` skips the lookup.
`people-sync whatsapp-links --output PATH` walks those pointers back through the
local address book and writes `{record id: whatsapp://send?phone=...}` to a 0600
file for `review --links`; the number is read in memory and lands only in that
private file and the private page, never in the estate.

## Communication history (`people-sync comm`)

`comm.py` reads Apple Messages, Apple call history and the WhatsApp desktop
stores and appends metadata-only events to `comm_<source>` streams. Three
properties to preserve, all tested in `tests/test_comm.py` (synthetic sqlite
fixtures with canary bodies; never a real store):

- **Metadata only, enforced by SQLite.** `opened()` snapshots each store into a
  private temp dir (APFS clone with its WAL, or a decompressed `.gz`) and sets an
  authorizer that denies every column outside `ALLOWED`. A new column is added
  to `ALLOWED` deliberately; never widen it to a body, subject, payload, name,
  preview or attachment column, and never catch the "not authorized" error -
  `run_import` re-raises it as a bug. The canary test fails if a body or raw
  handle reaches a record, the local state, an import row or the output.
- **Proven semantics, no inference.** Direct vs group comes from the source
  chat; a send counts only when the store says it was sent; a call is answered
  only on an explicit outcome code (Apple outgoing calls have none). The status
  and outcome mappings in comments were proven on real rows; changing one needs
  the same proof.
- **Idempotent and durable.** `State` (`comm.sqlite`, 0600) holds every
  accepted record keyed `(stream, event_id)`, a `landed` flag and the
  per-(source, instance) checkpoint, written in one transaction per run. The
  outbox is flushed with one `soma stream import` call per hub batch
  (`BATCH = 1000`, the worker's limit) and marked landed only on success. A
  transient exclusion (a pending send, a call whose chat row has not synced)
  younger than `HOLD_BACK` holds the checkpoint back.

Identity goes through `build_resolver`: `person_accounts` links joined in
memory to address-book phones/emails (local, plus `PEOPLE_SYNC_ADDRESSBOOK_HOST`
over ssh) and WhatsApp LID/number pairs. Numbers and emails are never written
anywhere; `participant_ref` is the findmy-cli `source_handle_key` hash.
Every `soma` subprocess comm starts gets `_hub_env()`: `SOMA_COMM_HUB_TOKEN`, when
set, replaces `SOMA_HUB_TOKEN` for those calls only.
`refresh` aggregates direct events per participant from the hub (`soma archive
query --raw`, DuckDB over landing, `count(DISTINCT event_id)`) or, when events
still wait in the outbox or the hub fails, from the local mirror with the same
SQL shape, then writes `communication_summaries` through `somadata` and
`ledger.batch_update`. The tables are operator-created (README); this code never
creates them.

## Logins

`people-sync login <platform>` signs that platform's dedicated Chrome
profile in, over CDP, at human pace: trusted per-key events (real `code`,
Shift modifier, `Input.insertText` only for a character no US key produces)
with 80-200 ms jitter, 300-900 ms pauses between fields, a mouse move then a
trusted click at an element's center. It is idempotent - an already signed-in
profile is detected and left alone before anything is typed, which is the
ordering to preserve when editing `_sign_in`.

**Never type into a field without proving it is the right one.** `_type_into`
is the only path that types, and it clicks, asserts the element IS
`document.activeElement` (never merely contains it), clears (select-all +
delete, then one Backspace per character where select-all is not a shortcut)
and verifies the value is empty before the first keystroke. Every element
predicate is built by `cdp.element_js`, which binds the FIRST VISIBLE match
of the selector - a real box plus `checkVisibility` with the opacity and
visibility options - and misses otherwise. Google's identifier page ships a
display:none password input ahead of the visible one: a bare `querySelector`
check matched it, so the click landed at (0,0) and the password was typed
into the visible email field and submitted. A prefilled field (LinkedIn)
that is typed into rather than cleared makes attempt 2 send a concatenated
value and burns the one retry. The predicates are JavaScript strings, so
`tests/test_dom_js.py` executes them in node against a stub DOM - the fake
site elsewhere only answers them by substring; keep both in step when a
predicate changes.

The signed-in detector is always `wait_for`, never a single `eval`:
client-rendered nav paints late, and one early sample reads a signed-in
profile as signed out.

Credentials never live in this repo or its config. Three commands supply
them, each run as `sh -c "<command>" people-sync-login <platform>` (so the
platform is `$1`), with a 60 s timeout; a non-zero exit or timeout halts the
login (screenshot, reason naming only the variable):

- `PEOPLE_SYNC_CREDENTIAL_COMMAND` - prints `{"username": ..., "password": ..., "totp": ...}`; `totp` is the current code or null
- `PEOPLE_SYNC_EMAIL_CODE_COMMAND` - prints the newest one-time code from email that arrived after `$PEOPLE_SYNC_CODE_AFTER` (ISO-8601 UTC: when the credentials were submitted; a reader that ignores it can hand back last attempt's code), or nothing if none has yet (polled every 5-10 s for 90 s)
- `PEOPLE_SYNC_SMS_CODE_COMMAND` - same, from SMS on the machine running the job

`PEOPLE_SYNC_CDP_APPROVE_COMMAND` (or `--approve-command`) is different in
kind: a command that approves the browser's remote-debugging prompt on hosts
that show one. `Browser.connect` starts it detached right before the
websocket upgrade (which is what raises the prompt) and only on the
approval-mode path; an explicit `--endpoint` is a dedicated profile with no
prompt, so the command is never run there.

`PEOPLE_SYNC_CDP_TARGET` attaches to a caller-owned tab, preserving its session
across login and scrape commands. The caller groups and closes that tab; the
CLI never creates a replacement or closes an explicitly selected target.

The product never knows what those commands do, and must not learn: no
credential store, no vault, no path from any machine belongs in this code.
Command output is a secret - it is used and dropped, never logged or written
to the state dir.

The 2FA dispatcher picks the field the site actually shows (TOTP, then
email, then SMS) and skips a kind it has no source for, so a site sharing
one input across kinds still works. Email/SMS codes are polled for up to
90 s with 5-10 s gaps.

Halt rules, all of which have tests:

- A captcha, a "confirm on your phone" prompt, an unusual-login
  interstitial, a page with no login form, or an unrecognized page after
  submit: screenshot to `<state dir>/login-<platform>-<ts>.png`, one
  `("login halted", platform=..., reason=...)` line, exit non-zero. Never
  guess at an unknown page.
- A password the site did not accept is retried exactly once
  (`MAX_PASSWORD_ATTEMPTS = 2`). There is never a third attempt - a lockout
  costs far more than a skipped run.
- ANY exception takes the halt path, not a traceback: only the exception
  type name is reported, because a message can carry a command line
  (`subprocess.TimeoutExpired` embeds the full argv) or page content. A code
  command that exits non-zero halts naming its env var rather than polling
  for 90 s.
- Logs carry platform, step, and reason only. Never a username, never a
  code, never page text - there is a test asserting no secret reaches the
  captured log output.

Challenge phrases live in `pace.py`: `CHALLENGE_MARKERS` is shared, and
`LOGIN_MARKERS` ("log in", "login") is the scraper-only half that the login
flow deliberately excludes. Phrases only, never bare nouns - a bare
"captcha" matches the reCAPTCHA badge that sits on ordinary login pages and
halted every run before it started.

Selectors are the one thing expected to drift: they all live in
`login_specs.py`, one entry per platform, and a stale one halts (loudly)
rather than typing into the wrong field.

## Write path

**`people_sync_records` and `people_sync_profiles` are this project's own
tables, not the `people` table.** The `people_sync_` prefix is the project
name (People Sync): `people_sync_records` is the ingest/resolution ledger and
`people_sync_profiles` the scraped-profile cache (a complete scrape capture
restores a tombstoned row; other writers leave tombstones alone). `people`
is the soma person table they resolve INTO, keyed by Notion page id. Never read one
expecting the other, and note that `FROM people` is a prefix of
`FROM people_sync_records` - match table names on a word boundary.

**Every soma write goes through `somadata.py`, which shells out to the
`soma` CLI. Never open `soma.db` with sqlite directly** - the hub's sync
depends on the CLI's bookkeeping, and a raw write is invisible to it. Soft
deletes only (`SET deleted_at = updated_at`); a hard delete is resurrected by
the next sync.

`somadata.sq()` quotes every value interpolated into SQL. Use it; do not
f-string a raw value into a query.

Every `soma sql` write costs seconds (a read is instant), so estate writes
are batched: `ledger.batch_update` turns a set of row updates into one
`UPDATE ... CASE <key>` statement per 200 rows, `ledger.imported_from_many`
checks and inserts evidence for a whole ingest in two round trips, and
`profile.upsert_profiles` does the same for profile rows (`upsert_profile`
is the one-item form). A source that writes rows one at a time in a loop
is the bug to fix, not a reason to add a scheduler or a daemon.

`ledger.imported_from(table, row_id, capture_key=None, capture_refs=())` attaches
whole-row `imported_from` evidence to each distinct retained key after successful
record/profile writes. IDs hash the capture key, destination table/row, relation
and field. Retries insert missing edges only, including when a Facebook handle
already equals its unique-name proposal. Deleted edges and source/profile rows
stay untouched. Duplicate ledger observations retain their distinct keys before
last-row deduplication; held IDs receive no import claims. Tombstoned records
are reported through `held` with reason `deleted-record`.

Promotion operations carry `raw_r2_key`; new `takeout` evidence references that
file, never the mutable profile row. The report exposes `missing_evidence` and
`legacy` record IDs. Missing captures block new promotion; historical profile-row
edges remain unchanged. Import-edge detail is null; promotion detail contains
only assertion properties. Replay remains proposal-only and preserves the
original capture identity/time without writing or claiming a fresh visit.

Birthdays are `YYYY-MM-DD`. A source that gives a month and day but no year
is stored ISO 8601 style as `--MM-DD`; filter with
`substr(birthday, -5)` when matching a month/day.

`people.id` is always a Notion People page id with the dashes stripped. New
people therefore get their Notion stub page first and the row second, which is
exactly what `new-person` does - never insert a `people` row with an invented
id.

## Triage reconcile (`people-sync reconcile`)

The three moves a `people-review` triage session repeats: `link` a pending
Google record onto an existing person, `merge` two people rows, `create` a
person from a Google record. `ignore` marks pending records as not someone
the user knows (they then appear in `people-sync unfollow`); `create --circle`
adds circles such as `Through <person>`. Dry run is the default and prints every statement;
`--apply` executes.

They are LOSSLESS by construction, which is the property to preserve when
editing them: an existing soma value is never overwritten. A conflicting
Google name part is appended to `notes` (`google_last_name: ...`), a replaced
name survives in `nickname` or as `aka: ...`, a conflicting birthday is printed
as `CONFLICT birthday` and dropped, circles are only ever unioned, and a merge
appends every conflicting loser scalar as `merged from ...`. Label and org
strings become circles verbatim (`CIRCLE_ALIASES` holds the one exception).

`merge` re-points every other cataloged soma column that references people
(`catalog_properties.ref_table = 'people'`: quotes, gift recipients, split
counterparties) before the loser is soft-deleted; estate rules refuse the delete
while a live row still points at it. `merge` never writes to Notion. It prints
every Notion anchor on the loser page for a manual re-point: the page's own
non-empty relation properties (Father, Mother, children lists and the People side
of every two-way relation; a relation past 25 entries is re-read whole from the
property endpoint), then pages found by querying the configured one-way relations
(`PEOPLE_SYNC_NOTION_RELATIONS`) and People's own `single_property` self
relations (Partner), every query followed through its cursors. One page is printed
once. The run ends with `NOTION RELATIONS CHECKED: N` only when every read
succeeded; a missing token, unset relation config or failed read prints
`NOTION RELATIONS INCOMPLETE` naming what was not checked, so silence never reads
as "no relations". Without any Notion configuration it prints `NOT CHECKED`.

Scripts are importable by their bare module name (`pyproject`'s pytest
`pythonpath` and ruff `src` both include `scripts`), which is what lets
`reconcile.py` reuse `google_cleanup.user_groups` and lets tests import it.

## Public social accounts

`public_accounts.py` implements `reconcile public <record_id>` with exactly
one of `--organization ID`, `--figure ID`, or `--festival ID`.
Owners are existing live rows in `organizations`, `public_figures`, or
`music_festivals`; users create them with the installed `soma` CLI.
`public_accounts` has `record_id` and the three optional owner refs, exactly
one populated. Read platform/handle/profile observations by joining the
ledger/cache, never by maintaining another copy.

Dry run is the default. Apply inserts the account relation before setting
the ledger to `public` and clearing its suggestion. Retry with the same
owner repairs an interrupted status write without duplicating the account.
Matched records, conflicting owners and tombstones require explicit resolution.
`ignore` refuses public accounts. Existing ingest preserves their status;
matching, personal triage and unfollow reports exclude them.
Catalog rules enforce valid owners, uniqueness and separation from people;
a check-only rule reports interrupted classifications. Schema is user state,
created and cataloged through `soma`, never installed from this repo.
Organizations describe social identities, with optional `places.organization_id`
for physical locations. Employment stays independent and has no organization ref.

## Unfollow (`people-sync unfollow`)

The default command and `--json` list ignored records whose `i_follow` is not
0, preserving profile URLs. `unfollow_actions.py` adds immutable one-hour
`plan` batches, read-only live `prepare`, interactive `apply`, verification-only
`resume`, and read-only `journal`. Preparation binds observed stable IDs and
relationship states without changing accounts or estate rows. Its final plan
retains the validated ledger snapshot. A plan binds exact ledger IDs and snapshots, platform/operation,
signed-in actor, canonical target URLs, observed remote numeric IDs and a full
SHA256 digest. The human types the exact digest phrase in a foreground canonical
TTY; no flags, environment values or pipes grant approval. Agents never type it.
Revalidate expiry and ignored ledger state after approval and before each action.

Instagram `unfollow` and Venmo `remove-friend` have executable adapters under
`scrape/`. Facebook has read-only preparation; apply is disabled until control
ownership and document binding are verified. LinkedIn `remove-connection`
remains an explicit plan operation whose apply is refused. Profile inspection and menu
opening have read-only live validation; final removal and its live postcondition
remain untested. Synthetic tests exercise strict identity-bound English controls.
Do not relax selectors or claim broader live validation. Facebook binds the
numeric authenticated actor ID; other adapters bind the authenticated handle.
The adapter checks actor/profile identity and mandatory bound numeric IDs,
warning markers and unique visible controls again within every click's JS turn.
A missing ID or unknown/ambiguous DOM halts; no broad-selector or API fallback.

Private XDG operational state contains 0400 plans and a 0600 SQLite journal in
0700 directories, with retained URLs for recovery and no credentials/full-page
captures. Serialize operations under both journal and scraper platform locks;
reuse Pacer and its shared block monitor. Persist attempt intent before clicks.
Failed/uncertain attempts cannot be retried by apply or a newly minted plan.
Resume only verifies attempted targets, never clicks, and accepts expired plans
for recovery. Unattempted targets stay untouched and require a new approved plan.

Only a positive live absence observation from a newly loaded document permits
completion. Instagram writes `i_follow=0`; friendship operations preserve that
independent flag and write `raw.people_sync_relationship` (operation, absent
state, actor, approved digest, verification time). The default queue omits the
completed relationship, while a later import can replace that raw observation.
These guarded writes go through somadata, followed by idempotent
`evidence_of` provenance from the approved manual review batch. Ledger drift
blocks that write; preserve ignored status and URLs. Journal `verified` means
remote absence was observed but bookkeeping may need repair; `done` follows
both writes. Recovery preserves an acknowledged `ledger_at` and skips the
completed ledger write; repeated provenance failures cannot make it stale.
Unfollowed records remain eligible for an explicitly selected friendship
removal. Unsupported and partial batches cannot print success.

## People onto Google (`people-sync push google`)

`push.py` is the one-way writer for the fields People owns on a linked Google
contact: company = `google_cleanup.company(circles)`, photo = the `contact_photo_id` row. It never
overwrites a Google org name/title People does not hold (`company_gaps`: a circle,
an employment, or the `people-sync.company` value it wrote). Its own writes are
marked in the contact's `clientData`; that marker, not a soma column, is the sync
state. `google-cleanup` leaves that company in place. Uploads reuse `port.upload_photo`, then the uploaded contacts are re-read for
a fresh etag before the `batchUpdateContacts` call, one per update mask.

## Address-book port (`people-sync port google`)

`port.py` reads each candidate's linked Apple cards through
`comm.read_address_books` (the same local + `PEOPLE_SYNC_ADDRESSBOOK_HOST` reader
comm uses) with `_CARD_SQL`, which returns the values written, the org/title and
nickname text the preview shows as context, presence flags for the note and
postal addresses, and the image blobs as hex (`card_photo` decodes Core Data's marker:
0x01 inline bytes, 0x02 an `_EXTERNAL_DATA` file name that `comm.read_external_data`
reads locally or over the same ssh host). Contact
values stay in memory: tests assert canary numbers, emails and birthdays never
reach stdout, ledger rows or provenance. The written name is always the People
row's parts (`name_parts`); Apple name fields are only compared and flagged.
Phone types come from `PHONE_TYPES`; anything else is `mobile`, reported as
assumed. Distinct values from several cards merge by digits (NANP leading 1
ignored) and casefolded email.

All live Google Contacts commands use the gog-compatible argv configured by
`PEOPLE_SYNC_GOOGLE_COMMAND` or `programs.people-sync.googleCommand`. Enroll the
command with a project-owned Contacts-only client and a secure keyring.
Missing configuration stops Google calls, and inherited access tokens cannot
override the enrolled command.

Apply creates ONE contact per `gog contacts batch create --from-file -` call
(gog promises no input/output order inside a batch; stdin keeps the body off
disk), inserts the pending ledger row before anything else can fail, then the
provenance edges (insert-missing, so a rerun repairs them), reads back with
`gog contacts raw`, and links via `reconcile.link` only on a clean `verify`.
A pending `google_contacts` row whose `raw.ported_from` names one of the
person's Apple records is resumed, never re-created. A create that gog does not
confirm stops the run naming the resource it may have made. `changes` treats
`ported_from` as bookkeeping (`RAW_NOISE`), since the next Google ingest
replaces that raw.

Photos: after a verified link, `_put_photo` calls `updateContactPhoto` through
`gog api call people v1 people.updateContactPhoto --body @/dev/stdin` (gog's `@-` is not
stdin; `/dev/stdin` keeps the base64 body on the `_gog` pipe, off argv and disk) and
confirms with `gog contacts raw` that a non-default CONTACT-source photo shows. A photo failure
never undoes the port; it names the `--photos-only` retry. `run_photos` (`--photos-only`)
reads ported people (`PORTED_SQL`), skips contacts that already have their own photo and
writes nothing to soma. Tests assert the image bytes never reach argv, stdout
or inserted rows.

## Updates to known contacts

`ledger.upsert(records, complete=True)` is for a whole inventory (an export,
a Google/Apple read whose payload says `complete`). Live rows missing from it
come back as `absent` (count plus matched ids); their known follow flags drop
to 0 and unknown ones stay null; `last_seen` keeps the last real sighting.
An empty or partial read must never pass `complete`, or every row reads as
gone. `changes.py` (`people-sync changes --since`) reads soma's
`history` for matched records and their profiles and lists value-to-value
changes; first fills are excluded (they belong to `promote`) and so are raw
bookkeeping keys (`RAW_NOISE`). It never writes.

## Venmo payment counterparties (`people-sync ingest venmo-payments`)

`venmo_payments.py` reads payments from `txns_venmo` (written by the finance
side, read here through `soma sql`) and links each to `venmo:<user id>`.
Edge ids are `txn:venmo:<txn id>:people_sync_records:venmo:<user id>`, the
shape the original one-off backfill used, so a run over existing data adds
nothing. The owner's side is the one the feed labels `you`; anything else
is skipped and counted. New counterparties go through `ledger.upsert`;
existing records are left alone, since the friends API's `raw` is richer.

## Platform vocabulary

`instagram`, `facebook`, `snapchat`, `linkedin`, `google_contacts`,
`apple_contacts`, `whatsapp`, `venmo`, `partiful`, `spotify`. The set is a
convention, not an enum, so nothing validates it - a typo is silent and
fragments every later query.

`person_accounts.platform` and `person_photos.platform` must agree: photos
join back to accounts on `(person_id, platform)`. Note that the ledger's
`people_sync_records.source` uses the same vocabulary, so `match.py` can copy it
straight across into `person_accounts.platform`.

Before adding a value, read sibling rows (`SELECT DISTINCT platform ...`) and
reuse an existing one verbatim.

## Privacy

Export capture uses `export-field-filter-v1`: unsafe or ambiguous allowed-field
values become missing CSV cells or JSON nulls without dropping row ordinals or
changing the original files. Malformed objects retain their row slots; unknown
top-level shapes and duplicate JSON keys/CSV headers fail explicitly.
`payload.field_exclusions` contains version 1 and entries with file role,
zero-based data-row ordinal, field path and fixed reason. A null ordinal means
file-level metadata; `field` plus an index identifies an excluded original
column/object member without retaining an unknown key, and `preamble` identifies
discarded CSV preamble text. No excluded value enters the manifest.
Canonical LinkedIn URLs and Instagram URLs/handles use the shared typed URL
boundary. LinkedIn permits a single decoded UTF-8 segment with Unicode letters,
marks, numbers and Pi/Pf quotation punctuation plus the existing ASCII `._-`;
controls, separators, residual escapes, dot traversal and credential markers fail.
Inspection never rewrites the URL or the parser's lowercased encoded record ID.
Export epochs are integer Unix seconds in `[0, 4102444800)` (1970 through 2099);
booleans, floats, strings and out-of-range values are excluded at capture and
rejected during revalidation. JSON null is the missing epoch representation.
Arbitrary free text retains generic privacy checks. Envelope validation
and offline replay reject unsafe retained values, even with a valid checksum.
Replay reports exclusions and missing-value effects as proposals; this is not
authorization to replace current ledger/cache fields. It does not apply changes.

Replay marks proposed records affected by permitted-field exclusions with
`Record.hold_existing`, an in-memory flag passed through `sources.retained_records`.
The flag follows the file role and retained record input, including the winning
duplicate proposal, and never becomes a ledger column or part of `raw`.
`ledger.upsert` holds flagged EXISTING rows completely unchanged, including
decisions, tombstones and timestamps, and continues eligible safe/new rows.
Its optional `held` result lists `record_id`, `capture_key` and a fixed reason;
held rows are excluded from `new`/`updated` counts. Import consumers must exclude
these held IDs from successful-import claims, including `imported_from` edges.

The repo is public-grade: no personal data in code, tests, fixtures, docs, or
commit messages. Concretely:

- Fixtures under `tests/fixtures/` are fully synthetic. Never sanitize a real
  export into a fixture; write a new one with invented names and handles.
- **Warnings log source, index, and reason only** - never the entry's
  contents. `log.warning("skipping malformed entry", source=..., index=i,
  reason=...)` is the shape; adding the name or handle leaks a person into the
  logs.
- Emails, phone numbers, and addresses never enter the ledger, a capture or a
  log. The Apple query selects presence counts (`phone_count`,
  `email_count`), not values, and the Google raw dict keeps names,
  memberships, organizations, birthdays, and the photo url only. Contact
  details reach soma through one path: `contact.py` (`pull google`), which
  reads the live contact and writes `person_phones`, `person_emails` and
  street rows of `person_locations` directly, each with an evidence edge to
  the Google ledger record.

That PII boundary is the reason `sources.py` builds a curated `raw` dict for
Google and Apple rather than storing the API response verbatim. If a new field
is needed, add it to that dict deliberately - do not widen it to the whole
response.

## Matcher contract

`match.py` errs toward leaving records pending, because a wrong auto-link
silently corrupts the contact graph while a missed one just lands in triage.
The rules, all of which have tests:

- Exact normalized equality only. No fuzzy matching, no edit distance.
  Normalization is casefold, strip accents, drop non-letters. Instagram
  matches on the handle's letters (spaces removed), every other source on the
  record's name.
- A record is considered only when exactly one person resolves from it.
- Uniqueness is enforced per `(person, source)`: two pending records from the
  SAME source resolving to one person is ambiguous and touches neither. The
  same person appearing in google AND apple is confirmation, not ambiguity.
- A person whose name normalizes to fewer than 2 words is never auto-matched;
  it becomes a `suggested_person_id` for triage instead.

Loosening any of these needs a test proving the new case and the old
never-auto-match cases still hold.

## TDD and tests

Tests first, always. `just test` (pytest), `just check` (ruff check + format
check, read-only), `just fmt` (ruff format + fix). All three must be clean
before a commit.

External effects are mocked: `somadata.sql` / `somadata.insert`, `httpx`, and
`subprocess`-backed helpers (`sources._run`). Nothing in the suite touches the
real estate, the network, or the address book. Mutation-test what you write:
break the field mapping, confirm the test fails.

`cli.py` looks parser and source functions up as module attributes at call
time rather than binding them at import, so tests can patch them - keep it
that way.

## Gotchas

- **`ModuleNotFoundError: No module named 'people_sync'`** means iCloud
  stamped the venv's editable `.pth` file hidden (Python 3.13+ ignores hidden
  `.pth`). `chflags nohidden` fixes it for one command at best - iCloud
  re-hides the file within seconds. The reliable form is to bypass the `.pth`:
  `PYTHONPATH=src uv run python -m people_sync ...`. `uv run --with .` is NOT
  a workaround - it can serve a stale cached wheel. `just test` is already
  immune: pyproject sets `pythonpath = ["src"]` for pytest.
- **Evicted iCloud files hang git and read as empty.** Re-materialize the
  working tree first:
  `find . -path ./.venv -prune -o -type f -print0 | xargs -0 cat > /dev/null`.
  A parser reporting 0 entries from a file that clearly has content is the
  same problem in `data/`.
- Facebook exports carry names only, so the record id is derived from the
  display name: two friends sharing a name collapse into one ledger row and
  one of them never reaches triage. `ledger.upsert` warns when it happens.
- LinkedIn's export includes blank rows with only a `Connected On` date for
  connections it cannot render. They are skipped with a warning; that is
  LinkedIn's data loss, not a parser bug.

`.superpowers/` is agent scratch (plans, task briefs, run reports) and is
gitignored - it holds personal data and never gets committed.


## Retained file storage

Soma owns person photos (`photos/people/`), record avatars
(`photos/records/`) and retained source snapshots (`profiles/`). This is an
approved shared-service contract: `photos.py` uses only `SOMA_HUB_URL` and
a dedicated `SOMA_HUB_TOKEN`, with separate `files:read:<prefix>/` and
`files:write:<prefix>/` grants for those three namespaces. Existing object
keys and rows stay stable. Every upload compares the key in the hub's reply
with the requested key and fails on any difference, so a recorded key always
names the stored object. No Cloudflare token or bucket config reaches
this client. Scrapes validate both settings before opening a source page.

## Notion credential boundary

People Sync owns a dedicated internal connection with Read content and
Insert content only. Connect exactly People, Gifts, Quotes, Trips and
Calendar. No Update content, comments, user information or agent access.
Notion applies those capabilities to every connected database, so Insert
content also applies to the four relation-check databases; the application
creates pages only in People. `NOTION_API_TOKEN` comes from this project's
environment, including the installed mini wrapper. Stub creation references
the stable `title` property ID. Relation checks are read-only; human
operators re-point relations and handle deletions.

## Private review page

`people-sync review` (`review.py`) renders prepared review-context JSON into an
offline HTML page using the packaged `review.html`. Pass repeated `--batch LABEL JSON`, a
`--photos` manifest mapping retained photo keys to local `photos/<filename>`
paths, and `--output` outside the repository. Download and verify retained
photos through the file service before rendering. No credentials enter the
HTML; the page makes no API requests or database writes.

Optional `--proposals JSON` supplies prepared identity clusters, keyed by
exact `json.dumps([batch, name], ensure_ascii=False)` group keys with Python's
default separators. Each proposal contains `clusters` and an optional
`question`; each cluster has `label`, `reason`, `person_ids`, `record_ids`,
and optional `uncertainty`. References are validated within their group with
separate person/record namespaces and no duplicate assignment. A question-only
proposal can have no clusters; an individual cluster must contain IDs.

Clusters show compact names, circles, Google context and clickable profile
thumbnails by default; full evidence remains under See full account details.
The page groups all saved evidence under these proposals, retains unassigned
items as unresolved, and accepts one approval or freeform correction per name
group. No proposal or no clusters means approval is disabled. This is a review
surface, not a matcher; photos never imply an identity link.

The snapshot digest depends only on the original evidence groups so existing
v1 browser saves remain recoverable. Each proposal has its own digest; changing
it invalidates that group's approval while preserving previous responses and
text for reference. V2 saves use `people-review:v2:<snapshot>` and never write
the original `people-review:v1:<snapshot>` key. JSON exports include proposals,
responses, prior responses, unresolved IDs, and the original legacy state.
Keep every generated page, image and decision export outside source control.
The optional `tests/review_browser.mjs` check exercises a synthetic page via
the chrome-control CDP bridge. It refuses to run outside `/review-smoke.html`,
expects the synthetic Batch Smoke groups Example, Next and Unresolved, and
restores their original browser saves after checking interactions.

Contact pull treats changed labels and same-key address details as explicit
conflicts. Accepted edits update the original row, preserve primary flags and
record evidence; ambiguous same-key source rows refuse mutation. Photo-change
reports include the first profile photo as well as replacements. The shipped
runbook owns contact label/country-code checks, self-card preservation and
reviewing new/changed photo and account links.
Google ingest and photo fetching share a non-default-photo selector: provider
silhouettes never become stored portraits or ledger photo URLs. Existing choices
are preserved; repairing an old choice requires reviewed identity/source evidence.

Communication refresh uses only exact GET records routes for its four streams,
with at most 20 objects/2 MB per page and a 10,000-page-per-stream scan budget.
Only HTTP 413 reduces that request's limit (20, 10, 5, 2, 1), retaining its exact
cursor/scope; a single-object 413 fails closed without partial aggregation. Validate and
dedupe original event IDs in private temporary SQLite, reuse local aggregates,
and discard the whole hub result on invalid/conflicting/incomplete reads. JSON
syntax, encoding and recursion failures are converted at the remote decode sites;
unrelated application exceptions must not be swallowed as parse failures. Preserve
the importer mirror/outbox fallback and never retry through archive SQL, manifest,
replay or broader credentials. The server grant/deployment and credential cutover
are independent owner operations; consumer source changes do not authorize them.
Reject a response chunk exceeding remaining capacity before copying it into the
decoded response buffer. That buffer cap is not a transport/decompression RSS cap.

## Preferred nickname export

Pull, push-contact and port Google load exact reviewed nickname decisions from
`$XDG_CONFIG_HOME/people-sync/nicknames.json` (default `~/.config`), overridden
by `--nicknames PATH`. JSON is `{ "<person-id>": { "nickname": "<exact current value>", "use": true } }`.
Use true only for an explicitly reviewed preferred name; false identifies a
reviewed alias that must keep the canonical given name. Nonblank nicknames
with no exact decision stop the contact pass before provider access. No automatic
classification or migration of existing values. Rename reconciliation preserves
previous names in aka notes, never populating nickname. Both export paths retain
middle/family names and canonical Soma identity. Pull recognizes the reviewed
projection without importing it into first_name; other Google edits still need
review. Photo-only operations do not load these decisions.
