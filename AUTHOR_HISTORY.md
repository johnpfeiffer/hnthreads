# Author activity history

Each analyzed thread can include an `authors.json` file alongside its insight and pattern artifacts. These files preserve **observed author activity and evidence**, not a numerical reputation score or a bot/shill designation.

## Per-thread author files

`threads/<item-id>/authors.json` contains every accessible comment ID for every handle in that thread's reconciled source snapshot. Each author record includes:

- All comment IDs and comment count
- Insightful, promotional-pattern, and first-hand comment IDs
- Topics, pattern categories, and promotion targets
- Public HN account creation date and karma when already fetched
- Metadata fetch/snapshot timestamps when available

Unfetched metadata remains null with `account_metadata_status: "not_fetched"`; it is never treated as a young or unknown-age account. The coverage object records the accessible-comment, author, insight, pattern, and account-metadata totals.

The files contain IDs and classifications rather than duplicating full comment text. Follow a comment ID to `https://news.ycombinator.com/item?id=<comment-id>` or consult the thread's existing analysis artifacts for retained text and rationale.

## Historical snapshot reconciliation

Some earlier threads continued growing after their original analyses. Their `authors.json` files index the reconstructed original classification population, not later unclassified activity. A `source_reconciliation` object records the cutoff, current accessible totals, excluded later comments, and any difference between original and currently recoverable unique-author counts.

For Argon, Microsoft, and Carbon, the currently accessible reconstruction contains one fewer unique author than the original artifact recorded. This is disclosed as historical source drift; no missing author or metadata is invented. Every retained insight and pattern ID is present in the corresponding author file. Neon and DeepSeek use their complete reconciled analysis snapshots.

## Build a cross-thread index

From the repository root:

```bash
python3 scripts/build-author-index.py --output authors/index.json
```

The generator scans every `threads/*/authors.json`, validates each file against its generated `insightful.full.json` and optional `astroturf.full.json` when present (falling back to legacy `insightful.json` and `astroturf.json`), and aggregates appearances by handle. The resulting index records:

- Thread and comment counts
- Insightful, first-hand, and pattern contributions
- Topics, pattern categories, and promotion targets
- Per-thread appearances with all relevant comment IDs
- The latest available account metadata snapshot

Output is deterministic except for the metadata already stored in the inputs. Regenerate it after adding a thread or refreshing a sweep, and review the diff.

To validate inputs without writing an index:

```bash
python3 scripts/build-author-index.py --check
```

To write the JSON to stdout instead of a file, omit `--output`.

## Interpretation

Author history must remain evidence-led:

- Do not infer coordination from repeated rhetoric, account age, or participation in multiple launch threads.
- Preserve dual-listed comments, substantive contributions, criticism, and non-repeat appearances.
- Do not propagate a pattern flag merely because the same handle appears elsewhere.
- Treat account karma and creation dates as public snapshots, not permanent attributes.
- A pattern classification describes rhetoric in a specific comment, not the author's overall character or credibility.
