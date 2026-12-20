# Profile enrichment, list commands, unfollow, promotion

## 6 - profile enrichment

Every social record gets its profile scraped (display name, bio, location,
hometown, school, work, links, counts, picture) into `people_sync_profiles`
with the picture stored content-addressed; each visit is a new retained
capture, and the profile row points at the latest one. Scrape before big
reconciliation batches.

The browser is any Chrome reachable over CDP (`PEOPLE_SYNC_CDP_ENDPOINT`)
whose profile holds the user's logins - a dedicated-profile Chrome on a
remote machine through an ssh port-forward is the usual shape (`chrome-control`
skill). Create the tab(s) yourself in a session window/group and pass them:

```bash
people-sync login <platform>                                   # idempotent: verifies the session, signs in only with the credential commands wired
people-sync scrape <platform> --max 100 --target <tab-id>      # one tab
people-sync scrape instagram --target <t1> --target <t2> ... --target <t10>   # up to ten coordinated tabs, one queue
people-sync scrape <platform> --record-id <source:id>          # one specific record
```

`scrape` prints `{"done": N, "skipped": N, "halted": <reason|null>}`.
Pacing lives in the CLI (8-25 s between pages, a break every 25 attempts,
staggered starts across tabs, no daily cap). Counters persist in the state
dir; a backfill can span many sessions, and later runs visit only new or
stale (180 days) records. A tombstoned profile row counts as visited for
the queue; `--record-id` recaptures it, and a complete capture restores the
row (the table is a latest-profile cache).

**Halts are final.** A source 401/403/429, a challenge or checkpoint page, a
visible account warning, browser loss, or any unexpected error stops every
tab, screenshots the page into the state dir, and leaves the rest pending.
Show the user the reason and screenshot; never dismiss a warning, never
auto-restart, and stop that platform's bulk collection after an
"unusual activity" / "high volume of profile access" warning. During a
long run, check the log and process at least every minute.

**Logins are human by default.** With the credential commands unset,
`login` only verifies. When a session expires, the user signs in and
completes 2FA in the shared Chrome; the session persists. Wired commands
type at human pace, retry a password once, and halt on any unknown page.

**When a site changes** ("no login form", "unrecognized page after submit",
"no header"): dump the live page's inputs/buttons over CDP, fix
`scrape/login_specs.py` or the platform extractor in the repo (TDD, synthetic
fixture; button selectors support `text=<label>`), release, reinstall. Tell
the user what moved.

**List commands** for sources whose export lacks profile links:
`list facebook` (friends page -> handles for name-only records, unique exact
name only), `list partiful` (walks `/mutuals` profile by profile; matches a
person only through an Instagram handle; built-in avatars are placeholders),
`list strava` and `list spotify` (followers + following, totals checked),
`list partiful-events [--since YYYY-MM-DD] [--refresh] [--event-id ID ...]`
(the signed-in user's past events they went to or hosted; a guest list is
click-walked so every guest resolves to a profile id, and a hosted event's
"Manage Guests" list is read in one go with the ids it already carries;
retained per event, and attendance lands on the Partiful records as
`raw.events` with the capture key; `promote` turns it into `person_events`
rows once a record is linked to a person). By default it walks only events
whose guest list is not retained yet, so a periodic run is a sweep of new
events; `--since` limits it to events on or after a date, `--refresh` re-walks
retained ones, and an explicit `--event-id` is always walked. It prints
`listed`, `already_retained`, and per walked event its `id`, `title`, `date`,
`guests` and `records` (an `error` marks a hidden or failed guest list; one
that failed mid-walk keeps what landed and can be re-walked by id). The
unmatched guests of one event are
`SELECT r.id, r.name, r.status FROM people_sync_records r, json_each(r.raw, '$.events') e WHERE r.source = 'partiful' AND json_extract(e.value, '$.id') = '<event id>' AND r.status = 'pending'`.
`queue` surfaces only
pending guests with a tie (see SKILL.md triage); pass the
chosen events to `propose --events` (`{record id: [titles]}`) so a lone
Partiful mutual who was at one of them earns a box.
`unfollow` (ignored accounts the user still follows, per platform with URLs; the
report's Unfollow line; re-ingesting an export clears the ones already done).

For requested removals, run `unfollow prepare --platform <source> --actor <account>
--record-id <id>` with the operator's CDP endpoint and grouped tab. Preparation
only reads live identity and relationship state, and saves a private exact plan.
Show the full batch before `unfollow apply <plan>`; the human must type its
exact terminal confirmation. Never enter that phrase for them. Instagram
unfollow and Venmo remove-friend have executable adapters. Facebook supports
read-only preparation; Facebook and LinkedIn removal refuse execution. Friendship absence does not
overwrite the independent follow flag. After interruption, `unfollow journal`
and `unfollow resume <original-plan>` verify outcomes without repeating removals.
`whatsapp-links --output PATH` (chat deep links for WhatsApp records whose number
is in the local address book; pass the file to `review --links` so each WhatsApp
card opens the chat in the desktop app for context).
Venmo's friend inventory comes from its authenticated `/v1/users/<id>/friends`
API with the session's bearer token held in memory only. Payment
counterparties come from the payments already in soma's `txns_venmo`:
`people-sync ingest venmo-payments` (no browser) gives every
person-to-person payment one `provenance` edge to its counterparty's record
`venmo:<user id>` - `imported_from` on the payment that first brings someone
in (creating a pending record), `mentions` after - deduplicated by account
id, never by name. Run it after every Venmo scrape; it is idempotent and
never rewrites an existing record. A counterparty the user does not know is
ignored, never a person; the payment still points at the record. A
check-time estate rule can hold the "every payment is linked" side; the
reverse does not hold (friends you never paid have no payment).

**Promotion.** `people-sync promote` (dry run; `--apply`) copies scraped
city / employer / birthday / picture onto matched people where the field is
empty, each with an `evidence_of` provenance edge to the retained capture;
conflicts are printed, never resolved automatically (a different current
city or employer, or a Partiful birthday month that disagrees with a known
birthday). A more or less specific form of a known value is not a conflict
(a city also matches its LinkedIn metro name - "Greater Boston", "New York
City Metropolitan Area" - and a state written out or abbreviated; a suburb
is still a different city), and a location that only names a country is not a city. A LinkedIn job is
promoted only when its capture classified the top-card org as a company.
`--platform` and `--kind` (repeatable) limit the plan; Partiful attendance is planned only
when `partiful` is included. Address-book pictures
come from their APIs (`photos store`). `photos rekey` (dry run; `--apply`)
moves any photo still stored under a legacy key a client cannot request. A matched Partiful profile also lists
the person's own Instagram / Snapchat / LinkedIn (plus TikTok and Twitter,
kept as links only while those are not platform values); the ones the person
lacks come back under `accounts` with their ledger record, if any. Each one
is the user's call: `reconcile link <person> <ledger record>`.

**Deciding conflicts.** `promote resolve --keep soma|source [--record ID]
[--field city|company|birthday ...] [--platform P ...] [--apply]` (dry run by
default; `--kind` is an alias of `--field`) decides the listed conflicts that
match. `--keep soma` records the source value as a `mentions` provenance edge
from its capture to the person; that conflict is no longer listed until the
source shows a different value. `--keep source` takes the source value
losslessly: open `person_locations` / `person_employments` rows are closed
(`end` = today) and a new open row is written with its `evidence_of` edge; a
birthday is updated in place (soma `history` keeps the old value). Birthdays
are decided one at a time: a selection that includes a birthday conflict is
refused unless `--record` is given. Bulk example: `promote resolve --keep soma
--field city --field company --apply`.
