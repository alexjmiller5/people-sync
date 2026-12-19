# Quality sweep queries

Short lists to work through with the user, every run:

```bash
soma sql "SELECT id, name FROM people WHERE deleted_at IS NULL AND (circle_ids IS NULL OR json_array_length(circle_ids) = 0) ORDER BY name"
soma sql "SELECT id, name FROM people WHERE deleted_at IS NULL AND notify_birthday = 1 AND birthday IS NULL"
soma sql "SELECT a.person_id, a.platform, a.handle FROM person_accounts a WHERE a.deleted_at IS NULL AND a.active = 1 AND NOT EXISTS (SELECT 1 FROM person_photos ph WHERE ph.deleted_at IS NULL AND ph.person_id = a.person_id AND ph.platform = a.platform)"
soma sql "SELECT c.id, c.name, count(*) n FROM people p, json_each(p.circle_ids) j JOIN circles c ON c.id = j.value WHERE p.deleted_at IS NULL GROUP BY c.id ORDER BY c.name"
soma sql "SELECT p.id, p.name FROM people p WHERE p.deleted_at IS NULL AND EXISTS (SELECT 1 FROM person_accounts a WHERE a.person_id = p.id AND a.platform = 'apple_contacts' AND a.deleted_at IS NULL) AND NOT EXISTS (SELECT 1 FROM person_accounts g WHERE g.person_id = p.id AND g.platform = 'google_contacts' AND g.deleted_at IS NULL) ORDER BY p.name"
```

The last list is Apple-only people: each is a `port google` candidate (see google-contacts.md).

A vocabulary fix is an estate-wide rename with the user's approval, never a
half-migrated pair of spellings.

**Photo and account links, every review:** choose the last completed review
as the cutoff, carrying unanswered findings forward. Run `changes --since`
for replaced and first profile photos. Also inspect newly created links and
changed link targets, because inserts have no cell-history event:

```sql
SELECT id, person_id, platform, source_id, created_at
FROM person_accounts WHERE deleted_at IS NULL AND created_at >= '<cutoff>';
SELECT row_id, old, new, created_at FROM history
WHERE tbl = 'person_accounts' AND col IN ('person_id', 'source_id', 'active', 'deleted_at')
  AND created_at >= '<cutoff>';
SELECT id, person_id, platform, r2_key, sha256, fetched_at
FROM person_photos WHERE deleted_at IS NULL AND fetched_at >= '<cutoff>';
```

Read the exact live person/source IDs and provenance, verify each stored
image's hash and show new/changed photos beside the current contact photo.
Include newly linked Apple Photos clusters. A shadow/default avatar is not a
replacement portrait; preserve the existing choice until the source and
identity are clear. Never infer identity from appearance or silently replace
`contact_photo_id`. Changed/removed links and unresolved disagreements stay
in the review queue, independent of photo picking.

**What changed on people already linked:**

```bash
people-sync changes --since <date of the last review>
```

Read-only. One row per changed value on a matched record or its scraped
profile (`field`, `old`, `new`, `at`, with the person): a new name or
spelling, a moved city, a new job, an edited birthday, a new photo
(`profile.avatar_sha256`), a dropped follow. A first fill (empty -> value)
is enrichment handled by `promote`, except the first profile photo, which is
also listed for review. Each row is a question for the user,
applied through `reconcile`, `promote` or a direct edit with its provenance
edge, never in bulk. Re-scrapes are what surface profile changes: matched
records are revisited once they are 180 days stale.
