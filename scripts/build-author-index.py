#!/usr/bin/env python3
"""Build a deterministic cross-thread author activity index from authors.json files."""
import argparse
import json
import sys
from pathlib import Path

SCHEMA_VERSION = 1
METADATA_STATUSES = {'fetched', 'partial', 'not_fetched'}
PATTERN_CATEGORIES = {
    'cheerful_anecdote', 'boosting', 'disclosed_googler', 'disclosed_deepseek',
    'hidden_promo', 'synthetic_persona', 'template_spam', 'baseless_disparagement',
    'astroturf_denial', 'seeding', 'cheerleading', 'off_topic_attack', 'forum_sliding',
    'motivated_bargaining', 'dispute_brigading', 'tone_policing',
    'response_astroturfing', 'promotional_mischief', 'coordinated_link', 'parrot',
}


def topics_for(entry):
    topics = entry.get('topics')
    if isinstance(topics, list):
        return topics
    return [
        category for category in entry.get('categories', [])
        if category != 'insightful' and category not in PATTERN_CATEGORIES
    ]


def entry_id(entry):
    return entry.get('id', entry.get('comment_id'))


def load_json(path):
    return json.loads(path.read_text())


def validate_thread(path):
    data = load_json(path)
    assert data['schema_version'] == SCHEMA_VERSION, path
    thread = data['thread']
    thread_id = int(thread['id'])
    assert path.parent.name == str(thread_id), path
    coverage = data['coverage']
    assert coverage['all_authors_included'] is True
    authors = data['authors']
    all_comments = []
    all_insights = []
    all_patterns = []
    all_first_hand = []
    for handle, author in authors.items():
        assert handle
        comments = author['comment_ids']
        insights = author['insightful_comment_ids']
        patterns = author['pattern_comment_ids']
        first_hand = author['first_hand_comment_ids']
        assert len(comments) == len(set(comments)), (thread_id, handle)
        assert set(insights) <= set(comments), (thread_id, handle)
        assert set(patterns) <= set(comments), (thread_id, handle)
        assert set(first_hand) <= set(insights), (thread_id, handle)
        assert author['comments_in_thread'] == len(comments)
        assert author['insightful_comments'] == len(insights)
        assert author['pattern_comments'] == len(patterns)
        assert author['first_hand_comments'] == len(first_hand)
        assert author['account_metadata_status'] in METADATA_STATUSES
        if author['account_metadata_status'] == 'fetched':
            assert author['account_created'] is not None
            assert author['account_karma'] is not None
        if author['account_metadata_status'] == 'not_fetched':
            assert author['account_created'] is None
            assert author['account_karma'] is None
        all_comments.extend(comments)
        all_insights.extend(insights)
        all_patterns.extend(patterns)
        all_first_hand.extend(first_hand)
    assert len(all_comments) == len(set(all_comments)), f'Duplicate cross-author comment IDs in {thread_id}'
    assert len(all_insights) == len(set(all_insights))
    assert len(all_patterns) == len(set(all_patterns))
    assert coverage['accessible_comments'] == len(all_comments)
    assert coverage['unique_authors'] == len(authors)
    assert coverage['insightful_comments'] == len(all_insights)
    assert coverage['pattern_comments'] == len(all_patterns)

    insight_path = path.parent / 'insightful.json'
    full_insight_path = path.parent / 'insightful.full.json'
    if full_insight_path.exists():
        insight_path = full_insight_path
    insight = load_json(insight_path)
    expected_insights = {entry_id(row) for row in insight.get('comments', [])}
    assert set(all_insights) == expected_insights, f'Insight index mismatch in {thread_id}'
    expected_topics = {handle: set() for handle in authors}
    expected_first_hand = set()
    for row in insight.get('comments', []):
        comment_id = entry_id(row)
        handle = row['author']
        assert comment_id in authors[handle]['insightful_comment_ids']
        expected_topics[handle].update(topics_for(row))
        if any('first_hand' in signal for signal in row.get('signals', [])):
            expected_first_hand.add(comment_id)
    assert set(all_first_hand) == expected_first_hand, f'First-hand index mismatch in {thread_id}'

    astro_path = path.parent / 'astroturf.json'
    full_astro_path = path.parent / 'astroturf.full.json'
    if full_astro_path.exists():
        astro_path = full_astro_path
    expected_patterns = set()
    expected_categories = {handle: set() for handle in authors}
    expected_targets = {handle: set() for handle in authors}
    if astro_path.exists():
        astro = load_json(astro_path)
        pattern_rows = astro.get('flagged_comments', astro.get('comments', []))
        expected_patterns = {entry_id(row) for row in pattern_rows}
        for row in pattern_rows:
            comment_id = entry_id(row)
            handle = row['author']
            assert comment_id in authors[handle]['pattern_comment_ids']
            expected_categories[handle].update(
                category for category in row.get('categories', []) if category != 'insightful'
            )
            if row.get('promotion_target'):
                expected_targets[handle].add(row['promotion_target'])
    assert set(all_patterns) == expected_patterns, f'Pattern index mismatch in {thread_id}'
    for handle, author in authors.items():
        assert author['topics'] == sorted(expected_topics[handle]), (thread_id, handle, 'topics')
        assert author['pattern_categories'] == sorted(expected_categories[handle]), (thread_id, handle, 'categories')
        assert author['promotion_targets'] == sorted(expected_targets[handle]), (thread_id, handle, 'targets')
    assert coverage['authors_with_account_metadata'] == sum(
        author['account_metadata_status'] == 'fetched' for author in authors.values()
    )
    return data, {
        'comments': all_comments,
        'insights': all_insights,
        'patterns': all_patterns,
        'first_hand': all_first_hand,
    }


def latest_metadata(appearances):
    candidates = []
    for appearance in appearances:
        if appearance['account_metadata_status'] == 'not_fetched':
            continue
        date = (
            appearance.get('account_metadata_fetched_at')
            or appearance.get('account_metadata_snapshot_date')
            or appearance.get('thread_analyzed_at')
            or appearance.get('thread_posted')
            or ''
        )
        candidates.append((date, appearance))
    if not candidates:
        return {
            'account_created': None,
            'account_karma': None,
            'account_metadata_status': 'not_fetched',
            'account_metadata_fetched_at': None,
            'account_metadata_snapshot_date': None,
            'thread_id': None,
        }
    _, appearance = max(candidates, key=lambda item: item[0])
    return {
        'account_created': appearance['account_created'],
        'account_karma': appearance['account_karma'],
        'account_metadata_status': appearance['account_metadata_status'],
        'account_metadata_fetched_at': appearance.get('account_metadata_fetched_at'),
        'account_metadata_snapshot_date': appearance.get('account_metadata_snapshot_date'),
        'thread_id': appearance['thread_id'],
    }


def build_index(threads_root):
    threads_root = Path(threads_root)
    aggregate = {}
    thread_summaries = []
    totals = {
        'comments': 0,
        'insightful_comments': 0,
        'pattern_comments': 0,
        'first_hand_comments': 0,
    }
    paths = sorted(threads_root.glob('*/authors.json'), key=lambda path: int(path.parent.name))
    assert paths, f'No authors.json files under {threads_root}'
    for path in paths:
        data, counts = validate_thread(path)
        thread = data['thread']
        thread_id = int(thread['id'])
        thread_summary = {
            'id': thread_id,
            'title': thread['title'],
            'url': thread['url'],
            'accessible_comments': data['coverage']['accessible_comments'],
            'unique_authors': data['coverage']['unique_authors'],
        }
        if data.get('source_reconciliation'):
            thread_summary['source_reconciliation'] = data['source_reconciliation']
        thread_summaries.append(thread_summary)
        totals['comments'] += len(counts['comments'])
        totals['insightful_comments'] += len(counts['insights'])
        totals['pattern_comments'] += len(counts['patterns'])
        totals['first_hand_comments'] += len(counts['first_hand'])
        for handle, author in data['authors'].items():
            item = aggregate.setdefault(handle, {
                'threads': [],
                'thread_count': 0,
                'comments': 0,
                'insightful_comments': 0,
                'pattern_comments': 0,
                'first_hand_comments': 0,
                'topics': set(),
                'pattern_categories': set(),
                'promotion_targets': set(),
                'appearances': [],
            })
            item['threads'].append(thread_id)
            item['thread_count'] += 1
            item['comments'] += author['comments_in_thread']
            for key in ['insightful_comments', 'pattern_comments', 'first_hand_comments']:
                item[key] += author[key]
            item['topics'].update(author['topics'])
            item['pattern_categories'].update(author['pattern_categories'])
            item['promotion_targets'].update(author['promotion_targets'])
            item['appearances'].append({
                'thread_id': thread_id,
                'thread_title': thread['title'],
                'thread_url': thread['url'],
                'thread_analyzed_at': thread.get('analyzed_at'),
                'thread_posted': thread.get('posted'),
                'comment_ids': author['comment_ids'],
                'comments': author['comments_in_thread'],
                'insightful_comment_ids': author['insightful_comment_ids'],
                'insightful_comments': author['insightful_comments'],
                'pattern_comment_ids': author['pattern_comment_ids'],
                'pattern_comments': author['pattern_comments'],
                'first_hand_comment_ids': author['first_hand_comment_ids'],
                'first_hand_comments': author['first_hand_comments'],
                'topics': author['topics'],
                'pattern_categories': author['pattern_categories'],
                'promotion_targets': author['promotion_targets'],
                'account_created': author['account_created'],
                'account_karma': author['account_karma'],
                'account_metadata_status': author['account_metadata_status'],
                'account_metadata_fetched_at': author['account_metadata_fetched_at'],
                'account_metadata_snapshot_date': author['account_metadata_snapshot_date'],
            })
    for item in aggregate.values():
        for key in ['topics', 'pattern_categories', 'promotion_targets']:
            item[key] = sorted(item[key])
        item['appearances'].sort(key=lambda appearance: appearance['thread_id'])
        assert item['thread_count'] == len(item['threads']) == len(item['appearances'])
        assert item['threads'] == sorted(item['threads'])
        for key in ['comments', 'insightful_comments', 'pattern_comments', 'first_hand_comments']:
            assert item[key] == sum(appearance[key] for appearance in item['appearances'])
        item['latest_account_metadata'] = latest_metadata(item['appearances'])
    totals['threads'] = len(thread_summaries)
    totals['unique_authors'] = len(aggregate)
    return {
        'schema_version': SCHEMA_VERSION,
        'threads': thread_summaries,
        'totals': totals,
        'authors': dict(sorted(aggregate.items())),
        'note': 'Observed author activity and evidence across available thread analyses. This is not a reputation score or proof of coordination.',
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--threads-root', type=Path, default=Path(__file__).resolve().parents[1] / 'threads')
    parser.add_argument('--output', type=Path, help='Write index JSON here; defaults to stdout.')
    parser.add_argument('--check', action='store_true', help='Validate inputs and print only a summary.')
    args = parser.parse_args()
    index = build_index(args.threads_root)
    if args.check:
        print(json.dumps({'status': 'ok', 'totals': index['totals']}, indent=2))
        return
    text = json.dumps(index, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
        print(json.dumps({'output': str(args.output), 'totals': index['totals']}, indent=2))
    else:
        sys.stdout.write(text)


if __name__ == '__main__':
    main()
