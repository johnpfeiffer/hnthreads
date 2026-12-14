#!/usr/bin/env python3
"""Build deterministic full views, author history, and README from a snapshot.

Judgment files contain no comment text, author, timestamp, depth, account
metadata, or handwritten counts. Every generated field comes from the hashed
snapshot, judgments, and optional public profiles/repeat-review inputs.
"""
import argparse
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from fetch_thread import read_snapshot, validate_snapshot

SCHEMA_VERSION = 2
CONFIDENCE_ORDER = {'high': 0, 'medium': 1, 'low': 2}
PATTERN_ORDER = ['disclosed_deepseek', 'cheerful_anecdote', 'boosting']
INSIGHT_KEYS = {'id', 'categories', 'topics', 'confidence', 'explanation', 'signals'}
PATTERN_KEYS = {
    'id', 'categories', 'confidence', 'explanation', 'signals',
    'promotion_target', 'deepseek_relevant_pattern',
}
PROMOTION_TARGETS = {'deepseek', 'anthropic', 'openai', 'google', 'other', 'mixed', 'none'}
GENERATED_FILES = ['insightful.full.json', 'astroturf.full.json', 'authors.json', 'README.md']


def json_text(payload):
    return json.dumps(payload, ensure_ascii=False, indent=2) + '\n'


def load_json(path):
    return json.loads(path.read_text())


def validate_judgments(snapshot, insight, astro):
    thread_id = int(snapshot['thread']['id'])
    accessible = {row['id'] for row in snapshot['comments'] if row['status'] == 'accessible'}
    for data, key, allowed in [
        (insight, 'comments', INSIGHT_KEYS),
        (astro, 'flagged_comments', PATTERN_KEYS),
    ]:
        assert data['schema_version'] == SCHEMA_VERSION
        assert data['thread_id'] == thread_id
        assert data['source_sha256'] == snapshot['fetch']['sha256'], 'Judgments are stale for this snapshot'
        rows = data[key]
        ids = [row['id'] for row in rows]
        assert len(ids) == len(set(ids))
        assert set(ids) <= accessible
        for row in rows:
            assert set(row) == allowed, (row['id'], sorted(set(row) ^ allowed))
            assert row['confidence'] in CONFIDENCE_ORDER
            assert row['explanation']
            assert row['categories'] and all(isinstance(item, str) for item in row['categories'])
            assert isinstance(row['signals'], list) and all(isinstance(item, str) for item in row['signals'])
    assert all(row['categories'] == ['insightful'] and row['topics'] for row in insight['comments'])
    assert all(
        row['promotion_target'] in PROMOTION_TARGETS
        and isinstance(row['deepseek_relevant_pattern'], bool)
        for row in astro['flagged_comments']
    )
    return {row['id']: row for row in insight['comments']}, {
        row['id']: row for row in astro['flagged_comments']
    }


def pattern_group(entry):
    if 'disclosed_deepseek' in entry['categories']:
        return 0
    if 'cheerful_anecdote' in entry['categories']:
        return 1
    return 2


def build_outputs(thread_dir, snapshot_path):
    snapshot = read_snapshot(snapshot_path)
    source = validate_snapshot(snapshot)
    insight_data = load_json(thread_dir / 'insightful.json')
    astro_data = load_json(thread_dir / 'astroturf.json')
    insight, astro = validate_judgments(snapshot, insight_data, astro_data)
    profiles_path = thread_dir / 'profiles.json'
    profiles = load_json(profiles_path) if profiles_path.exists() else {}
    repeat_path = thread_dir / 'repeat-review.json'
    repeat_review = load_json(repeat_path) if repeat_path.exists() else {'repeaters': [], 'non_repeaters': []}
    narrative_path = thread_dir / 'narrative.md'
    narrative = narrative_path.read_text().strip() if narrative_path.exists() else ''

    accessible = [row for row in snapshot['comments'] if row['status'] == 'accessible']
    by_id = {row['id']: row for row in accessible}
    author_counts = Counter(row['author'] for row in accessible)
    fetch = snapshot['fetch']
    posted = snapshot['thread']['posted']

    def account(author):
        profile = profiles.get(author, {})
        if profile.get('status') != 'ok':
            return None, None
        return profile.get('account_created'), profile.get('account_karma')

    def common_entry(comment_id, judgment):
        comment = by_id[comment_id]
        created, karma = account(comment['author'])
        return {
            'id': comment_id,
            'author': comment['author'],
            'url': f'https://news.ycombinator.com/item?id={comment_id}',
            'created_at': comment['created_at'],
            'depth': comment['depth'],
            'parent_author': comment['parent_author'],
            'categories': [],
            'topics': None,
            'confidence': judgment['confidence'],
            'signals': judgment['signals'],
            'why': judgment['explanation'],
            'text': comment['text'],
            'author_comments_in_thread': author_counts[comment['author']],
            'account_created': created,
            'account_karma': karma,
        }

    insight_entries = []
    for comment_id, judgment in insight.items():
        entry = common_entry(comment_id, judgment)
        entry['categories'] = ['insightful']
        entry['topics'] = judgment['topics']
        if comment_id in astro:
            entry['categories'].extend(astro[comment_id]['categories'])
            entry['promotion_target'] = astro[comment_id]['promotion_target']
            entry['deepseek_relevant_pattern'] = astro[comment_id]['deepseek_relevant_pattern']
        insight_entries.append(entry)
    insight_entries.sort(key=lambda row: (CONFIDENCE_ORDER[row['confidence']], row['created_at'], row['id']))

    astro_entries = []
    for comment_id, judgment in astro.items():
        entry = common_entry(comment_id, judgment)
        entry['categories'] = list(judgment['categories'])
        if comment_id in insight:
            entry['categories'].append('insightful')
            entry['topics'] = insight[comment_id]['topics']
        entry['promotion_target'] = judgment['promotion_target']
        entry['deepseek_relevant_pattern'] = judgment['deepseek_relevant_pattern']
        astro_entries.append(entry)
    astro_entries.sort(key=lambda row: (
        pattern_group(row), CONFIDENCE_ORDER[row['confidence']], row['created_at'], row['id']
    ))
    insight_by_id = {row['id']: row for row in insight_entries}
    astro_by_id = {row['id']: row for row in astro_entries}

    thread = {
        **snapshot['thread'],
        'analyzed_at': fetch['fetched_at'][:10],
        'total_comments': len(accessible),
        'unique_authors': len(author_counts),
    }
    unavailable = [row for row in snapshot['comments'] if row['status'] != 'accessible']
    recovered = [row for row in accessible if row['recovered_item_lookup']]
    fetch_verification = {
        'snapshot_sha256': fetch['sha256'],
        'snapshot_fetched_at': fetch['fetched_at'],
        'apis': fetch['apis'],
        'algolia_tree_comments': fetch['algolia_descendant_records'],
        'recovered_item_lookups': len(recovered),
        'recovered_noshow_replies': sum('noshow' in row['rendered_classes'] for row in recovered),
        'recovered_recent_replies': sum('noshow' not in row['rendered_classes'] for row in recovered),
        'rendered_text_repairs': len(snapshot['recovery']['rendered_text_repair_ids']),
        'rendered_html_rows': fetch['rendered_comment_rows'],
        'firebase_descendants': fetch['firebase_descendants'],
        'morelink_count': fetch['morelink_count'],
        'exact_rendered_text_matches': fetch['exact_rendered_text_matches'],
        'api_text_fallbacks': [
            {'id': row['id'], 'author': row['author'], 'text_source': row['text_source']}
            for row in accessible if row['api_text_fallback']
        ],
        'unavailable_comments': [
            {'id': row['id'], 'author': row['author'], 'status': row['status'], 'placeholder': row['placeholder']}
            for row in unavailable
        ],
        'recovery_errors': snapshot['recovery']['individual_lookup_errors'],
        'note': f"{len(accessible)} accessible comments were built from the hashed snapshot; {len(unavailable)} unavailable, flagged, deleted, or dead records remain documented without text.",
    }
    methodology = (
        'The gzip snapshot is the immutable source of truth for this build. Judgment files contain only comment '
        'IDs and human/model review decisions. This build verifies the snapshot hash and derives all comment '
        'fields, author context, summaries, account-age lists, and README statistics. Pattern classifications '
        'describe rhetorical patterns, never proof of bots, shilling, coordination, or bad faith.'
    )

    author_index = {}
    for entry in sorted(insight_entries, key=lambda row: row['created_at']):
        author_index.setdefault(entry['author'], []).append(entry['id'])
    author_index = dict(sorted(author_index.items(), key=lambda item: (-len(item[1]), item[0])))
    topic_counts = Counter(topic for entry in insight_entries for topic in entry['topics'])
    insight_summary = {
        'insightful_comments': len(insight_entries),
        'unique_authors': len({row['author'] for row in insight_entries}),
        'share_of_classifiable_thread': round(100 * len(insight_entries) / len(accessible), 1),
        'by_confidence': {
            level: sum(row['confidence'] == level for row in insight_entries)
            for level in ['high', 'medium', 'low']
        },
        'by_topic': dict(sorted(topic_counts.items(), key=lambda item: (-item[1], item[0]))),
        'first_hand_comments': sum('first_hand_experience' in row['signals'] for row in insight_entries),
        'dual_listed_pattern_comments': len(set(insight_by_id) & set(astro_by_id)),
        'note': 'Topics are multi-label. Confidence reflects classification strength, not verification of every external claim.',
    }

    young_cutoff = date.fromisoformat(posted[:10]) - timedelta(weeks=6)
    week_cutoff = date.fromisoformat(posted[:10]) - timedelta(weeks=1)
    young_by_author = {}
    for entry in sorted(astro_entries, key=lambda row: row['created_at']):
        created = entry['account_created']
        if created and date.fromisoformat(created) >= young_cutoff:
            detail = young_by_author.setdefault(entry['author'], {
                'author': entry['author'],
                'account_created': created,
                'account_karma': entry['account_karma'],
                'comment_ids': [row['id'] for row in astro_entries if row['author'] == entry['author']],
                'deepseek_relevant_pattern': False,
            })
            detail['deepseek_relevant_pattern'] |= entry['deepseek_relevant_pattern']
    young_details = list(young_by_author.values())

    repeaters = []
    for repeat in repeat_review.get('repeaters', []):
        matching = [comment_id for comment_id in repeat['matching_deepseek_comment_ids'] if comment_id in astro_by_id]
        if matching:
            repeaters.append({
                'author': repeat['author'],
                'prior_threads': repeat['prior_threads'],
                'matching_deepseek_comment_ids': matching,
                'matched_pattern': repeat['matched_pattern'],
                'confidence': repeat['confidence'],
            })
    non_repeaters = [
        {
            'author': repeat['author'],
            'prior_threads': repeat['prior_threads'],
            'deepseek_comment_ids': repeat['deepseek_comment_ids'],
            'why': repeat['why'],
        }
        for repeat in repeat_review.get('non_repeaters', [])
    ]
    unresolved = sorted({
        row['author'] for row in astro_entries
        if row['account_created'] is None or row['account_karma'] is None
    })
    relevant_count = sum(row['deepseek_relevant_pattern'] for row in astro_entries)
    present_categories = {category for row in astro_entries for category in row['categories'] if category != 'insightful'}
    category_order = [category for category in PATTERN_ORDER if category in present_categories]
    category_order += sorted(present_categories - set(category_order))
    summary_category_order = PATTERN_ORDER + sorted(present_categories - set(PATTERN_ORDER))
    prolific = {author for author, ids in author_index.items() if len(ids) >= 2}
    required_profiles = {row['author'] for row in astro_entries} | prolific
    if profiles_path.exists():
        assert required_profiles <= set(profiles), sorted(required_profiles - set(profiles))
    required_unresolved = sorted(author for author in required_profiles if profiles.get(author, {}).get('status') != 'ok')
    astro_summary = {
        'flagged_comments': len(astro_entries),
        'unique_flagged_authors': len({row['author'] for row in astro_entries}),
        'by_category': {
            category: sum(category in row['categories'] for row in astro_entries)
            for category in summary_category_order
        },
        'by_confidence': {
            level: sum(row['confidence'] == level for row in astro_entries)
            for level in ['high', 'medium', 'low']
        },
        'deepseek_relevant_pattern_comments': relevant_count,
        'deepseek_relevant_share_of_classifiable_thread': round(100 * relevant_count / len(accessible), 1),
        'competitor_directed_cheer_comments': sum(
            not row['deepseek_relevant_pattern']
            and row['promotion_target'] not in {'none', 'deepseek'}
            and bool(set(row['categories']) & {'cheerful_anecdote', 'boosting'})
            for row in astro_entries
        ),
        'mixed_target_pattern_comments': sum(row['promotion_target'] == 'mixed' for row in astro_entries),
        'disclosed_deepseek_authors': len({
            row['author'] for row in astro_entries if 'disclosed_deepseek' in row['categories']
        }),
        'pre_disclosure_comments': sorted(
            row['id'] for row in astro_entries if 'pre_disclosure' in row['signals']
        ),
        'accounts_created_within_6wks_of_thread': [row['author'] for row in young_details],
        'young_account_details': young_details,
        'accounts_created_within_1wk_of_thread': [
            row['author'] for row in young_details
            if date.fromisoformat(row['account_created']) >= week_cutoff
        ],
        'repeat_summary': {
            'previously_flagged_authors_reappearing': len(repeaters) + len(non_repeaters),
            'repeaters': len(repeaters),
            'non_repeaters': len(non_repeaters),
        },
        'repeat_offenders': repeaters,
        'repeat_non_repeaters': non_repeaters,
        'account_metadata_unresolved': unresolved,
        'required_profile_count': len(required_profiles),
        'resolved_required_profiles': len(required_profiles) - len(required_unresolved),
        'required_account_metadata_unresolved': required_unresolved,
        'note': 'DeepSeek-relevant counts exclude disclosure-only comments. Competitor cheer is tracked separately. These are rhetorical patterns, not proof of astroturfing or coordinated accounts.',
    }

    insight_artifact = {
        'thread': thread,
        'fetch_verification': fetch_verification,
        'methodology': methodology,
        'summary': insight_summary,
        'author_index': author_index,
        'comments': insight_entries,
    }
    astro_artifact = {
        'thread': thread,
        'fetch_verification': fetch_verification,
        'methodology': methodology,
        'summary': astro_summary,
        'flagged_comments': astro_entries,
    }

    authors = {}
    for comment in accessible:
        authors.setdefault(comment['author'], {
            'comment_ids': [], 'comments_in_thread': 0,
            'insightful_comment_ids': [], 'insightful_comments': 0,
            'pattern_comment_ids': [], 'pattern_comments': 0,
            'first_hand_comment_ids': [], 'first_hand_comments': 0,
            'topics': set(), 'pattern_categories': set(), 'promotion_targets': set(),
            'account_created': None, 'account_karma': None,
            'account_metadata_status': 'not_fetched',
            'account_metadata_fetched_at': None,
            'account_metadata_snapshot_date': None,
        })
        author = authors[comment['author']]
        author['comment_ids'].append(comment['id'])
        author['comments_in_thread'] += 1
    for entry in insight_entries:
        author = authors[entry['author']]
        author['insightful_comment_ids'].append(entry['id'])
        author['insightful_comments'] += 1
        author['topics'].update(entry['topics'])
        if any('first_hand' in signal for signal in entry['signals']):
            author['first_hand_comment_ids'].append(entry['id'])
            author['first_hand_comments'] += 1
    for entry in astro_entries:
        author = authors[entry['author']]
        author['pattern_comment_ids'].append(entry['id'])
        author['pattern_comments'] += 1
        author['pattern_categories'].update(category for category in entry['categories'] if category != 'insightful')
        if entry.get('promotion_target'):
            author['promotion_targets'].add(entry['promotion_target'])
    for handle, author in authors.items():
        profile = profiles.get(handle, {})
        if profile.get('status') == 'ok':
            author['account_created'] = profile['account_created']
            author['account_karma'] = profile['account_karma']
            author['account_metadata_status'] = 'fetched'
            author['account_metadata_fetched_at'] = profile.get('fetched_at')
            author['account_metadata_snapshot_date'] = thread['analyzed_at']
        for key in ['topics', 'pattern_categories', 'promotion_targets']:
            author[key] = sorted(author[key])
        for key in ['comment_ids', 'insightful_comment_ids', 'pattern_comment_ids', 'first_hand_comment_ids']:
            author[key].sort()
    authors_payload = {
        'schema_version': 1,
        'thread': {
            key: thread.get(key) for key in ['id', 'title', 'url', 'source_url', 'posted', 'analyzed_at', 'total_comments']
        },
        'source_snapshot': {
            'path': 'source.json.gz',
            'sha256': fetch['sha256'],
            'fetched_at': fetch['fetched_at'],
        },
        'coverage': {
            'all_authors_included': True,
            'accessible_comments': len(accessible),
            'unique_authors': len(authors),
            'insightful_comments': len(insight_entries),
            'pattern_comments': len(astro_entries),
            'authors_with_account_metadata': sum(
                author['account_metadata_status'] == 'fetched' for author in authors.values()
            ),
            'note': 'Every accessible comment ID is indexed by author. Account metadata is null when it was not fetched. This is observed activity evidence, not a reputation score.',
        },
        'authors': dict(sorted(authors.items())),
    }

    def handles(items):
        return ', '.join(f'`{item}`' for item in items) if items else 'None'

    pattern_share = round(100 * len(astro_entries) / len(accessible), 1)
    profile_sentence = (
        f"All {len(required_profiles)} required public HN profiles resolved."
        if not required_unresolved else
        f"{len(required_profiles) - len(required_unresolved)} of {len(required_profiles)} required profiles resolved; unresolved metadata remains null: {handles(required_unresolved)}."
    )
    category_text = ', '.join(
        f"{astro_summary['by_category'][category]} `{category}`" for category in category_order
    )
    readme = f'''# {thread['title']}

Analysis of the [Hacker News discussion]({thread['url']}), posted on {posted[:10]} and linked to the [original submission]({thread['source_url']}).

## Artifacts

- [`source.json.gz`](source.json.gz): immutable hashed snapshot with accessible and unavailable comment records, recovery provenance, APIs, and fetch time.
- [`insightful.json`](insightful.json) and [`astroturf.json`](astroturf.json): slim judgment-only inputs tied to the snapshot hash.
- [`insightful.full.json`](insightful.full.json) and [`astroturf.full.json`](astroturf.full.json): generated enriched views with source text and computed summaries.
- [`authors.json`](authors.json): generated activity history for every accessible comment and handle.

## Computed coverage

| Metric | Result |
| --- | ---: |
| Accessible comments | {len(accessible)} |
| Unique authors | {len(author_counts)} |
| Insightful comments | {len(insight_entries)} ({insight_summary['share_of_classifiable_thread']}%) |
| High/medium/low-confidence insights | {insight_summary['by_confidence']['high']} / {insight_summary['by_confidence']['medium']} / {insight_summary['by_confidence']['low']} |
| First-hand experience comments | {insight_summary['first_hand_comments']} |
| Pattern comments | {len(astro_entries)} ({pattern_share}%) |
| High/medium/low-confidence patterns | {astro_summary['by_confidence']['high']} / {astro_summary['by_confidence']['medium']} / {astro_summary['by_confidence']['low']} |
| DeepSeek-relevant patterns | {relevant_count} ({astro_summary['deepseek_relevant_share_of_classifiable_thread']}%) |
| Dual-listed insightful and promotional | {insight_summary['dual_listed_pattern_comments']} |

## Source snapshot

Fetched at `{fetch['fetched_at']}` with SHA-256 `{fetch['sha256']}`. The snapshot contains {len(snapshot['comments'])} total records and {len(accessible)} accessible comments. It records {len(recovered)} successful individual-item recoveries, {fetch['exact_rendered_text_matches']} rendered-text matches, {len(fetch['api_text_fallback_ids'])} API-text fallbacks, and {len(unavailable)} unavailable, flagged, deleted, or dead records.

Refresh only by creating a new snapshot version with `tools/fetch_thread.py`, then review and commit that version. Do not manually edit a committed snapshot.

## Computed promotional-pattern analysis

- Categories: {category_text}. Categories can overlap.
- {relevant_count} DeepSeek-relevant comments; {astro_summary['competitor_directed_cheer_comments']} competitor-directed and {astro_summary['mixed_target_pattern_comments']} mixed-target pattern comments are tracked separately.
- {len(young_details)} pattern authors had accounts created within six weeks: {handles(astro_summary['accounts_created_within_6wks_of_thread'])}.
- {len(astro_summary['accounts_created_within_1wk_of_thread'])} of those accounts were created within one week: {handles(astro_summary['accounts_created_within_1wk_of_thread'])}.
- Repeat review records {len(repeaters)} repeaters and {len(non_repeaters)} non-repeaters. Account age and repetition are descriptive, not evidence of coordination.

## Author history

`authors.json` indexes {len(accessible)} accessible comment IDs across {len(authors)} handles. It links insight, first-hand, and pattern IDs and includes {authors_payload['coverage']['authors_with_account_metadata']} resolved public account snapshots. Unfetched metadata remains null. This is observed activity evidence, not a reputation score.

## Reproduce and validate

```bash
python3 tools/fetch_thread.py {thread['id']} --verify
python3 tools/build.py {thread['id']} --check
```

{profile_sentence}

{narrative}
'''
    outputs = {
        'insightful.full.json': json_text(insight_artifact),
        'astroturf.full.json': json_text(astro_artifact),
        'authors.json': json_text(authors_payload),
        'README.md': readme,
    }
    stats = {
        **source,
        'insights': len(insight_entries),
        'patterns': len(astro_entries),
        'deepseek_relevant_patterns': relevant_count,
        'dual_listed': insight_summary['dual_listed_pattern_comments'],
        'required_profiles': len(required_profiles),
        'resolved_required_profiles': len(required_profiles) - len(required_unresolved),
    }
    return outputs, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('thread_id', type=int)
    parser.add_argument('--thread-dir', type=Path)
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--check', action='store_true', help='Verify generated files without modifying them.')
    args = parser.parse_args()
    thread_dir = args.thread_dir or Path(__file__).resolve().parents[1] / 'threads' / str(args.thread_id)
    snapshot_path = args.snapshot or thread_dir / 'source.json.gz'
    outputs, stats = build_outputs(thread_dir, snapshot_path)
    if args.check:
        mismatches = [
            name for name, text in outputs.items()
            if not (thread_dir / name).exists() or (thread_dir / name).read_text() != text
        ]
        if mismatches:
            raise RuntimeError(f'Generated files are stale or missing: {mismatches}')
        print(json.dumps({'status': 'ok', 'checked_files': GENERATED_FILES, **stats}, indent=2))
        return
    for name in GENERATED_FILES:
        (thread_dir / name).write_text(outputs[name])
    print(json.dumps({'status': 'ok', 'written_files': GENERATED_FILES, **stats}, indent=2))


if __name__ == '__main__':
    main()
