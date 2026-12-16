# Snapshot-plus-judgments workflow

The DeepSeek 1214 thread is the first thread using this architecture.

## 1. Fetch a source snapshot

From the repository root:

```bash
python3 tools/fetch_thread.py 50889013 --refresh
```

This writes `threads/50889013/source.json.gz`. The gzip JSON contains:

- Story metadata, fetch timestamp, and API URLs
- Every normalized comment record, including accessible, flagged, deleted, dead, and unavailable records
- Parent IDs, depth, author, creation time, exact normalized text, and text provenance
- Rendered-only recovery attempts and errors
- Computed comment/author/status counts and a SHA-256 content hash

A committed snapshot is immutable. `--refresh` creates a new snapshot version for review and a new commit; it is not a license to edit an existing committed snapshot manually. Previous committed versions remain available in Git history.

Verify without fetching or writing:

```bash
python3 tools/fetch_thread.py 50889013 --verify
```

For reproducible tests, populate a cache with `source.json`, `thread.html`, `firebase.json`, and `recovered/`, then use `--cache-dir <path> --offline --fetched-at <iso-time> --output <new-path>`.

## 2. Store only judgments

`insightful.json` and `astroturf.json` use schema version 2. Both contain only:

- `thread_id` and `source_sha256` provenance
- Comment IDs
- Categories, topics where applicable, confidence, explanation, and signals
- Promotion target and DeepSeek relevance for pattern judgments

They contain no comment text, author, comment timestamp, depth, account metadata, author counts, or handwritten summary counts. The snapshot hash makes stale judgment files fail the build.

Optional auxiliary inputs are `profiles.json` for public account snapshots, `repeat-review.json` for evidence-based repeat verdicts, and `narrative.md` for non-generated narrative sections.

## 3. Build derived artifacts

```bash
python3 tools/build.py 50889013
```

This verifies the snapshot and generates:

- `insightful.full.json`
- `astroturf.full.json`
- `authors.json`
- `README.md`

Full views contain the enriched source fields for consumers that need them. All summaries, author indexes, dual-listing, account-age lists, repeat counts, and README tables are computed.

Check that committed generated files exactly match their inputs without modifying them:

```bash
python3 tools/build.py 50889013 --check
```

A successful sweep therefore requires a verified snapshot, complete reviewed decisions for every accessible comment, refreshed required profiles, migrated slim judgments, and a clean deterministic build check.
