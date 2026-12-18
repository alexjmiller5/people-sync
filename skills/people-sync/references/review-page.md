# The review page

```bash
people-sync propose --batch "<label>" <context.json> [--batch ...] [--google-groups <labels.json>] [--cues <cues.json>] [--links <links.json>] [--vocabulary <vocabulary.json>] --output <proposals.json>
people-sync review  --batch "<label>" <context.json> [--batch ...] --photos <manifest.json> --proposals <proposals.json> --output <dir>/index.html
```

`propose` clusters each name group on concrete signals only - the same full
name, a handle that spells or abbreviates a name, a surname with a small typo,
a shared place/school/era cue (Google label names via `--google-groups`,
extra cue text per id via `--cues`), or a shared phone number via `--links`
(`{record id: [record ids]}`, built from WhatsApp `contact_refs`). Anything
unconnected is its own proposed person. Fuzzy joins carry an uncertainty
note. Cues come only from the user's vocabulary file
(`--vocabulary`, default `$XDG_CONFIG_HOME/people-sync/vocabulary.json`):
`{"aliases": {"<phrase>": ["<cue>", ...]}, "circles": {"<regex>": ["<cue>", ...]}}`,
aliases matched in profile, label and `--cues` text, circle patterns against
whole circle and label names. No file, no cue matches. Proposals never
change the page's evidence, so regenerating them keeps the user's saved responses; a group whose proposal changed asks again.

Contexts are prepared JSON per name group (`current_people`,
`google_candidates`, `profiles`), the photo manifest maps stored keys to
local `photos/<file>` paths you downloaded and hash-verified through the
file service, and proposals are your suggested identity clusters with a
reason each. The page is offline, private (0600, outside any checkout),
makes no requests, and shows each proposed person as a box: the user drags
cards between boxes, drags a box onto another to combine them, or drops a
card on "separate person" / "ignore", then "Looks right" approves that
arrangement (the export carries it); the text box is for anything drag
cannot say. Apply only what was approved, box by box.
Photos are for the user to inspect, never automatic face matching.
