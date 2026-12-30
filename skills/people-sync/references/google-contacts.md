# Google Contacts: port, pull, push, cleanup

## Contact quality at every review

People review owns these checks; a general compliance run routes findings
here. Read the canonical phones/emails and linked source captures together.
Known personal mobile numbers use `mobile`; retain explicit work, landline
and fax labels. Email labels describe the address's evidenced purpose
(personal/home, work, school or a supported custom label), never a guess
from a domain. Missing or conflicting labels are review items.

Every phone needs an explicit country calling code. Use a source's verified
international/canonical form when available, retaining extensions and all
original evidence. A local-only number needs confirmed country context;
never prepend a country code based on residence, device locale or a default.
Keep unresolved values intact and report them for review. Neither a label
repair nor formatting authorizes dropping a distinct number or email.

Read `pull google --output` every review: label changes to existing phones
and emails, and edits within an existing postal address, are conflicts that
require an explicit `--accept` decision. Missing values also need a decision.
Keep the original row ID and primary flag when accepting an edit. Preview
and read back approved destination changes; preserve unrelated Google fields.

`pull google --output` includes a `phone_review` section for stored Google values,
even when the ordinary drift items are empty. `push google --field contact`
previews the phone corrections separately and applies them only for selected
`--person` IDs. A format or missing-type repair writes the phone list and
review mark, preserving other contact fields. Confirm proposed Mobile labels
and calling codes first. An unresolved calling code holds the contact update.

## 4 - address-book port

Apple Contacts is an inbox; Google is the canonical address book. Every person
with an `apple_contacts` account and no `google_contacts` one gets a Google
contact:

```bash
people-sync port google                    # preview - always first, with the user
people-sync port google --person <id> ...  # limit to some people (repeatable)
people-sync port google --person <id> --apply # after approval for this person
people-sync port google --photos-only      # ported people whose Google contact has only the default photo
```

The preview prints, per person, the People id and the name parts that will be
written (always the reviewed `people` name, never the Apple name fields), phone
count and types, email count, birthday yes/no, the photo (`yes (will upload)`,
`skipped (<reason>)` or `no`), flags, and what stays out of Google; never a
number, email, birthday or image. Go through every flag before `--apply`:

- `Apple card name '...' differs from People` - the card's name fields often
  carry context ("X's Friend", a role): record it in People (circles,
  `person_relations` `met_through`, notes) if it is not there yet. People's
  name is what Google gets.
- `People has no name parts; split from its name` / `name parts ... do not
  spell the People name` - fix the People name or parts first if the split is
  wrong.
- Confirm every `assumed mobile` proposal and any format or type changes.
  Matching explicit numbers on linked Apple cards or reviewed Soma rows can
  supply a calling code. A reviewed Soma label can resolve a source conflict.
  Record confirmed phone details in Soma and preview again when the port holds
  a card for a missing calling code or conflicting labels.
- `skip:` lines (org/title, nickname, note, postal addresses) are not
  written. The org/title and nickname text is shown: it is usually context
  ("Y's friend"), so check People holds it. An address the user wants in
  Google is added there by hand.
- `photo: skipped (...)` - the image could not be read; add it in Google by
  hand or fix the cause and run `--photos-only` later.

A `SKIP` person has an unreadable card (the Mac holding it is asleep:
`PEOPLE_SYNC_ADDRESSBOOK_HOST`) or nothing to port. `--apply` creates, reads
back, records the `google_contacts` ledger row and links it, then uploads the
card's photo through `gog api call` (the full image, else the thumbnail; the
larger of two cards) and reads it back; a rerun finds nothing to do or resumes a half-done port. A
`PHOTO FAILED` line leaves the link in place and names the `--photos-only`
rerun that retries it. `--photos-only` lists every ported person whose Apple
card has a photo: `PHOTO ... yes (will upload)` where the Google contact shows
only the default photo, `SKIP` where it already has its own; it writes nothing
to soma. The Apple card is never edited or
deleted; that is the user's call. The next `ingest google` refreshes the new
record's `raw`.

## 4b - push People onto Google

Use the photo/contact preview at each review. Company output needs its own
reviewed format before enabling that field:

```bash
people-sync push google --field photo --field contact  # preview first
people-sync push google --field photo --field contact --person <id> ...
people-sync push google --field photo --field contact --apply  # approved people only
```

- **Company** = the person's circles in order, joined with ", ". A Google company
  or title People does not hold (not a circle, not an employment, not a value
  `push` wrote) is a `SKIP` naming it: record it in People, then rerun.
- **Photo** = the `person_photos` row `people.contact_photo_id` names (set it to one
  of the person's own live photos when the user picks their contact picture).
  No contact picture = Google's photo is left alone. `people-sync photos pick`
  (dry run, then `--apply`) fills missing ones: the photo already on the Google
  contact, else the first source in `--order` (default Instagram, the person's
  Google profile picture, then the other platforms); a pick never replaces one.
  A picture Google already shows is only marked by the push, never re-uploaded.

`--field company` / `--field photo` limits a push to one field.

The preview prints `PUSH <name> (<id>) -> <resource>` with `company: old -> new`
and `photo: yes (will upload)`. Apply uploads photos, then writes each contact in
People API batches with its etag and reads the result back (`WROTE`, `VERIFY
FAILED`, `PHOTO FAILED`). Its writes are marked in the contact's `clientData`, so a
rerun only writes what changed and re-uploads a picture deleted in Google.

### Review a Google contact photo

Run `people-sync photos review --person <people-id>` for an exact identity.
The command reads Google Contacts and Soma and reports the current Google
image digest separately from the selected People photo. Repeat `--person`
for a small reviewed batch of up to ten contacts. A new or relinked contact
enters first-look review. Default, missing, and unreadable responses remain
distinct.

Keep the preview JSON private. After the user accepts that exact preview,
rerun the same scope with `--accept <preview.json>`. The command reads the
photo and binding again and records the reviewed baseline locally in
`$XDG_STATE_HOME/people-sync/google-photo-review.json` (default state root
`~/.local/state`). Accepting a baseline leaves both Google Contacts and Soma
unchanged. A stale preview or unreadable image cannot update the baseline.

## 4c - contact fields: pull, decide, push

```bash
people-sync pull google --output drift.json     # preview, always first
people-sync pull google --apply                 # import adds, mark contacts with nothing open
people-sync pull google --apply --accept decisions.json   # {item id: google|soma}
people-sync push google --field contact         # preview
people-sync push google --field contact --person <id> --apply # reviewed person
```

Every linked contact carries a review mark (`people-sync.contact` in its
`clientData`: the People id it was reviewed for and the fingerprint of its
contact fields as last reviewed; relinking the contact to another person makes it new again). Against
it a contact is `new`, `unchanged` (any difference is soma's newer state) or
`changed` (edited in Google since). `pull` lists per contact: **add** (a Google
value soma lacks: a number, an email, a current address, name parts that spell
the People name, a birthday or its year; `--apply` writes it with an evidence
edge from the Google ledger record), **missing** (a value soma holds that a
changed contact lost) and **conflict** (a different name or birthday). Missing
and conflict items wait for the user: build the review page from
`--output`, then `--accept` maps each item id to `google` (take Google's side
into soma: a lost number is retired, a lost address gets an end date) or `soma`
(keep soma; push restores Google). Birthday conflicts follow the user's own
ruling (each one individually). A contact with nothing open is marked;
`push google --field contact` writes names (never the middle name, which stays in soma), numbers, emails, current
addresses and birthday from soma onto marked, unchanged contacts only, reads
them back and re-marks them. A contact never pulled is counted, never written.

## 5 - Google write-back cleanup

Once a Google contact's labels are circles and its org is an employment
row, clear them from Google:

```bash
people-sync google-cleanup             # dry run - always first
people-sync google-cleanup --apply     # with the user watching
```

It clears a label or org only when that exact value is already in
soma (the company `push google` writes is never cleared), re-reads the live contact before clearing an org, and prints
`SKIP <name>: ...` for anything else. A SKIP is a triage to-do, not an error.

## Reviewed preferred names in Google Contacts

Before pull, push-contact or port, review each nonblank People nickname: some
values are historical merge aliases. Store decisions outside the checkout in
`~/.config/people-sync/nicknames.json` (or `$XDG_CONFIG_HOME/people-sync/nicknames.json`):

```json
{"<person-id>": {"nickname": "<exact current value>", "use": true}}
```

`use: true` selects that reviewed preferred nickname as Google's givenName,
retaining the family name. `use: false` keeps the canonical name for a
reviewed alias. Missing/stale decisions stop the pass before provider access;
never create decisions by guessing or bulk treating aliases as preferences.
`--nicknames PATH` overrides the file for pull, push and port. Use the same
reviewed file for preview and application. Ordinary per-contact preview, Google
drift/etag and apply gates still apply. No blanket contact push is implied.
Rename reconciliation retains previous names as aka notes rather than inserting
them as preferred nicknames. Existing nickname values remain untouched.

### The rare whole-name exception

`people.google_contacts_name` is for the very few people whose Google contact must
carry a different name altogether, such as "Mom". Leave it blank for everyone
else: blank means Google follows the People name and the nickname decision above.
When set, pull, push-contact and port treat that text as Google's whole name (first
word given, the rest family) and leave the People name and nickname untouched. A
rename made in Google comes back as a `google_contacts_name` conflict; accepting
`google` changes only this column. Set or clear it only when the user asks; never use
it for a nickname, a spelling fix or a relationship label.
