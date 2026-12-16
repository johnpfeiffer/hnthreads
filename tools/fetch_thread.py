#!/usr/bin/env python3
"""Fetch an immutable, hashed Hacker News comment-tree snapshot.

The snapshot at threads/<id>/source.json.gz is the source of truth for a build.
A later --refresh creates a new snapshot version for a new commit; committed
snapshots are never edited manually. Use --offline with a populated cache for
reproducible tests, and --verify to check a snapshot without changing it.
"""
import argparse
import concurrent.futures
import datetime as dt
import gzip
import hashlib
import html
import json
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

SCHEMA_VERSION = 1
PLACEHOLDERS = {'', '[deleted]', '[flagged]', '[dead]'}
REPO_ROOT = Path(__file__).resolve().parents[1]


def clean(raw):
    if raw is None:
        return ''
    text = re.sub(
        r'<a\s+[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
        lambda match: html.unescape(match.group(1))
        if html.unescape(match.group(1)) == html.unescape(match.group(2))
        else f'{html.unescape(match.group(2))} ({html.unescape(match.group(1))})',
        raw,
        flags=re.DOTALL,
    )
    text = re.sub(r'<(p|div|pre|blockquote)[^>]*>', '\n\n', text)
    text = re.sub(r'<br\s*/?>', '\n', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = html.unescape(text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


class CommentParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.current = None
        self.comment_tag = None
        self.comment_depth = 0
        self.morelinks = 0

    def finish_current(self, text):
        self.rows.append({
            'id': self.current['id'],
            'author': self.current['author'],
            'classes': self.current['classes'],
            'depth': self.current['indent'] + 1 if self.current['indent'] is not None else None,
            'text': text,
        })
        self.current = None
        self.comment_tag = None
        self.comment_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set(attrs.get('class', '').split())
        if tag == 'tr' and 'athing' in classes and 'comtr' in classes and attrs.get('id', '').isdigit():
            self.current = {
                'id': int(attrs['id']), 'author': None, 'indent': None,
                'classes': sorted(classes), 'parts': [], 'flagged_container': False,
            }
        elif tag == 'a' and 'morelink' in classes:
            self.morelinks += 1
        if self.current is not None and tag == 'a':
            href = html.unescape(attrs.get('href', ''))
            if href.startswith('user?id='):
                self.current['author'] = href.split('=', 1)[1].split('&', 1)[0]
        if self.current is not None and tag == 'td' and 'ind' in classes and attrs.get('indent', '').isdigit():
            self.current['indent'] = int(attrs['indent'])
        if self.current is not None and tag == 'div' and {'comment', 'noshow'} <= classes:
            self.current['flagged_container'] = True
        if self.current is not None and not self.comment_depth and tag in {'div', 'span'} and 'commtext' in classes:
            self.comment_tag = tag
            self.comment_depth = 1
        elif self.current is not None and self.comment_depth and tag == self.comment_tag:
            self.comment_depth += 1
        if self.current is not None and self.comment_depth:
            self.current['parts'].append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.current is not None and self.comment_depth:
            self.current['parts'].append(f'</{tag}>')
            if tag == self.comment_tag:
                self.comment_depth -= 1
                if self.comment_depth == 0:
                    self.finish_current(clean(''.join(self.current['parts'])))

    def handle_data(self, data):
        if self.current is not None and self.comment_depth:
            self.current['parts'].append(data)
        elif self.current is not None and self.current['flagged_container'] and data.strip():
            self.finish_current(clean(data))


class MoreLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and 'morelink' in attrs.get('class', '').split() and attrs.get('href'):
            self.hrefs.append(html.unescape(attrs['href']))


def walk(node, story_id, parent_id=None, depth=0):
    if not isinstance(node, dict):
        return []
    row = {
        'id': int(node['id']),
        'parent_id': int(node['parent_id']) if node.get('parent_id') is not None else parent_id,
        'story_id': int(node.get('story_id') or story_id),
        'author': node.get('author'),
        'created_at': node.get('created_at'),
        'text_raw': node.get('text'),
        'text': clean(node.get('text')),
        'type': node.get('type'),
        'dead': bool(node.get('dead')),
        'deleted': bool(node.get('deleted')),
        'depth': depth,
    }
    rows = [row]
    for child in node.get('children') or []:
        rows.extend(walk(child, story_id, int(node['id']), depth + 1))
    return rows


def download(url):
    last_error = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(request, timeout=45) as response:
                return response.read()
        except Exception as error:
            last_error = error
            time.sleep(1.2 * (attempt + 1))
    raise last_error


def fetch_comment(comment_id):
    last_error = None
    for attempt in range(3):
        for kind in ('comments', 'items'):
            url = f'https://hn.algolia.com/api/v1/{kind}/{comment_id}'
            try:
                request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(request, timeout=30) as response:
                    return comment_id, json.load(response), None
            except Exception as error:
                last_error = str(error)
        time.sleep(1.2 * (attempt + 1))
    return comment_id, None, last_error


def load_cached_or_download(path, url, refresh, offline):
    if path.exists() and not refresh:
        return path.read_bytes()
    if offline:
        raise FileNotFoundError(f'Offline input is missing: {path}')
    payload = download(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    time.sleep(1.0)
    return payload


def content_for_hash(snapshot):
    return {
        'thread': snapshot['thread'],
        'comments': snapshot['comments'],
        'recovery': snapshot['recovery'],
    }


def content_hash(snapshot):
    payload = json.dumps(content_for_hash(snapshot), ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(payload).hexdigest()


def validate_snapshot(snapshot, expected_thread_id=None):
    assert snapshot['schema_version'] == SCHEMA_VERSION
    thread_id = int(snapshot['thread']['id'])
    if expected_thread_id is not None:
        assert thread_id == expected_thread_id
    comments = snapshot['comments']
    ids = [row['id'] for row in comments]
    assert len(ids) == len(set(ids))
    assert ids == sorted(ids)
    accessible = [row for row in comments if row['status'] == 'accessible']
    assert all(row['text'] and row['author'] for row in accessible)
    assert all(row['text'] is None for row in comments if row['status'] != 'accessible')
    assert all(row['story_id'] == thread_id for row in comments)
    fetch = snapshot['fetch']
    assert fetch['comment_count'] == len(accessible)
    assert fetch['record_count'] == len(comments)
    assert fetch['unique_authors'] == len({row['author'] for row in accessible})
    assert fetch['counts_by_status'] == dict(sorted(Counter(row['status'] for row in comments).items()))
    assert fetch['counts_by_text_source'] == dict(sorted(Counter(
        row['text_source'] for row in accessible
    ).items()))
    assert fetch['exact_rendered_text_matches'] == sum(
        row['text_source'] == 'rendered_hn' for row in accessible
    )
    assert fetch['api_text_fallback_ids'] == sorted(
        row['id'] for row in accessible if row['api_text_fallback']
    )
    assert fetch['sha256'] == content_hash(snapshot)
    return {
        'thread_id': thread_id,
        'accessible_comments': len(accessible),
        'records': len(comments),
        'unique_authors': fetch['unique_authors'],
        'sha256': fetch['sha256'],
    }


def read_snapshot(path):
    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        return json.load(handle)


def write_snapshot(snapshot, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode()
    temporary = output.with_suffix(output.suffix + '.tmp')
    with temporary.open('wb') as handle:
        with gzip.GzipFile(filename='', mode='wb', fileobj=handle, compresslevel=9, mtime=0) as compressed:
            compressed.write(raw)
    os.replace(temporary, output)


def build_snapshot(thread_id, cache_dir, fetched_at, refresh, offline):
    cache_dir.mkdir(parents=True, exist_ok=True)
    base_urls = {
        'source.json': f'https://hn.algolia.com/api/v1/items/{thread_id}',
        'firebase.json': f'https://hacker-news.firebaseio.com/v0/item/{thread_id}.json',
        'thread.html': f'https://news.ycombinator.com/item?id={thread_id}',
    }
    payloads = {
        name: load_cached_or_download(cache_dir / name, url, refresh, offline)
        for name, url in base_urls.items()
    }
    source = json.loads(payloads['source.json'])
    firebase = json.loads(payloads['firebase.json'])
    assert int(source['id']) == thread_id

    parser = CommentParser()
    page = 1
    current_path = cache_dir / 'thread.html'
    while True:
        raw_html = current_path.read_text()
        parser.feed(raw_html)
        links = MoreLinks()
        links.feed(raw_html)
        if not links.hrefs:
            break
        assert len(links.hrefs) == 1
        page += 1
        assert page <= 30
        next_path = cache_dir / f'thread-p{page}.html'
        url = urllib.parse.urljoin('https://news.ycombinator.com/', links.hrefs[0])
        load_cached_or_download(next_path, url, refresh, offline)
        current_path = next_path
    rendered = {row['id']: row for row in parser.rows}
    assert len(rendered) == len(parser.rows)

    records = []
    for child in source.get('children') or []:
        records.extend(walk(child, thread_id, thread_id, 0))
    by_id = {row['id']: row for row in records}
    assert len(by_id) == len(records)
    rendered_only = sorted(set(rendered) - set(by_id))
    recovered_dir = cache_dir / 'recovered'
    recovered_dir.mkdir(exist_ok=True)
    errors = {}
    fetch_ids = [
        comment_id for comment_id in rendered_only
        if refresh or not (recovered_dir / f'{comment_id}.json').exists()
    ]
    if offline:
        fetch_ids = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(fetch_comment, comment_id) for comment_id in fetch_ids]
        for index, future in enumerate(concurrent.futures.as_completed(futures), 1):
            comment_id, payload, error = future.result()
            if error:
                errors[str(comment_id)] = error
                error_path = recovered_dir / f'{comment_id}.error.json'
                error_path.write_text(json.dumps({'id': comment_id, 'error': error}, indent=2) + '\n')
            else:
                (recovered_dir / f'{comment_id}.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
                error_path = recovered_dir / f'{comment_id}.error.json'
                if error_path.exists():
                    error_path.unlink()
            print(f'Recovered {index}/{len(futures)} individual lookups', flush=True)
            time.sleep(1.0)
    for comment_id in rendered_only:
        error_path = recovered_dir / f'{comment_id}.error.json'
        if error_path.exists():
            errors[str(comment_id)] = json.loads(error_path.read_text())['error']
    unexpected = {
        comment_id: error for comment_id, error in errors.items()
        if rendered[int(comment_id)]['text'] not in PLACEHOLDERS
    }
    assert not unexpected, unexpected
    recovered = {}
    for comment_id in rendered_only:
        path = recovered_dir / f'{comment_id}.json'
        if path.exists():
            payload = json.loads(path.read_text())
            recovered[comment_id] = {
                'id': comment_id,
                'parent_id': payload.get('parent_id'),
                'story_id': int(payload.get('story_id') or thread_id),
                'author': payload.get('author'),
                'created_at': payload.get('created_at'),
                'text_raw': payload.get('text'),
                'text': clean(payload.get('text')),
                'type': payload.get('type'),
                'dead': bool(payload.get('dead')),
                'deleted': bool(payload.get('deleted')),
                'depth': 0,
            }

    comments = []
    for comment_id in sorted(set(rendered) | set(by_id) | set(recovered)):
        html_row = rendered.get(comment_id)
        record = by_id.get(comment_id) or recovered.get(comment_id) or {}
        html_text = html_row['text'] if html_row else ''
        api_text = record.get('text') or ''
        deleted = bool(record.get('deleted')) or html_text == '[deleted]' or api_text == '[deleted]'
        dead = bool(record.get('dead')) or html_text == '[dead]' or api_text == '[dead]'
        text = None
        text_source = None
        repaired = False
        if not deleted and not dead:
            if html_text not in PLACEHOLDERS | {'[delayed]'}:
                text = html_text
                text_source = 'rendered_hn'
                repaired = api_text == '[delayed]'
            elif api_text not in PLACEHOLDERS | {'[delayed]'}:
                text = api_text
                text_source = 'recovered_item' if comment_id in recovered else 'algolia_story_tree'
        if text:
            status = 'accessible'
        elif deleted:
            status = 'deleted'
        elif dead:
            status = 'dead'
        elif '[flagged]' in {html_text, api_text}:
            status = 'flagged'
        else:
            status = 'unavailable'
        comments.append({
            'id': comment_id,
            'parent_id': record.get('parent_id'),
            'story_id': int(record.get('story_id') or thread_id),
            'author': (html_row or {}).get('author') or record.get('author'),
            'created_at': record.get('created_at'),
            'depth': (html_row or {}).get('depth') or (record.get('depth', 0) + 1),
            'parent_author': None,
            'status': status,
            'text': text,
            'text_source': text_source,
            'api_text_fallback': bool(text and html_text in PLACEHOLDERS),
            'recovered_item_lookup': comment_id in recovered,
            'rendered_classes': (html_row or {}).get('classes') or [],
            'placeholder': None if text else (html_text or api_text or None),
            'source_text_repaired': repaired,
        })
    by_comment_id = {row['id']: row for row in comments}
    for row in comments:
        if row['parent_id'] != thread_id:
            parent = by_comment_id.get(row['parent_id'])
            row['parent_author'] = parent['author'] if parent else None

    accessible = [row for row in comments if row['status'] == 'accessible']
    recovery = {
        'rendered_only_ids': rendered_only,
        'algolia_only_ids': sorted(set(by_id) - set(rendered)),
        'individual_lookup_ids': sorted(recovered),
        'individual_lookup_errors': [
            {'id': int(comment_id), 'error': error} for comment_id, error in sorted(errors.items())
        ],
        'rendered_text_repair_ids': sorted(row['id'] for row in accessible if row['source_text_repaired']),
        'unavailable_comment_ids': sorted(row['id'] for row in comments if row['status'] != 'accessible'),
    }
    snapshot = {
        'schema_version': SCHEMA_VERSION,
        'thread': {
            'id': thread_id,
            'title': source.get('title'),
            'url': f'https://news.ycombinator.com/item?id={thread_id}',
            'source_url': source.get('url'),
            'posted': source.get('created_at'),
            'story_author': source.get('author'),
        },
        'fetch': {
            'fetched_at': fetched_at,
            'apis': {
                'algolia_tree': base_urls['source.json'],
                'rendered_hn': base_urls['thread.html'],
                'firebase_story': base_urls['firebase.json'],
                'individual_items': 'https://hn.algolia.com/api/v1/{comments|items}/<comment-id>',
            },
            'comment_count': len(accessible),
            'record_count': len(comments),
            'unique_authors': len({row['author'] for row in accessible}),
            'counts_by_status': dict(sorted(Counter(row['status'] for row in comments).items())),
            'counts_by_text_source': dict(sorted(Counter(row['text_source'] for row in accessible).items())),
            'exact_rendered_text_matches': sum(row['text_source'] == 'rendered_hn' for row in accessible),
            'api_text_fallback_ids': sorted(row['id'] for row in accessible if row['api_text_fallback']),
            'algolia_descendant_records': len(records),
            'algolia_top_level_comments': len(source.get('children') or []),
            'rendered_comment_rows': len(rendered),
            'firebase_descendants': firebase.get('descendants'),
            'html_pages': page,
            'morelink_count': parser.morelinks,
            'sha256': None,
        },
        'recovery': recovery,
        'comments': comments,
    }
    snapshot['fetch']['sha256'] = content_hash(snapshot)
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('thread_id', type=int)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--cache-dir', type=Path)
    parser.add_argument('--refresh', action='store_true', help='Fetch a new snapshot version and permit replacing an uncommitted output.')
    parser.add_argument('--offline', action='store_true', help='Use only cached primary sources and recoveries.')
    parser.add_argument('--verify', action='store_true', help='Verify an existing snapshot without fetching or writing.')
    parser.add_argument('--fetched-at', help='Explicit ISO timestamp for deterministic offline tests.')
    args = parser.parse_args()
    output = args.output or REPO_ROOT / 'threads' / str(args.thread_id) / 'source.json.gz'
    if args.verify:
        result = validate_snapshot(read_snapshot(output), args.thread_id)
        print(json.dumps({'status': 'ok', **result}, indent=2))
        return
    if output.exists() and not args.refresh:
        raise RuntimeError(f'Snapshot exists: {output}. Use --refresh to create a new version for a new commit.')
    if args.offline and args.refresh:
        raise RuntimeError('--offline cannot be combined with --refresh; use an unambiguous cached or live fetch.')
    fetched_at = args.fetched_at or dt.datetime.now(dt.timezone.utc).isoformat()
    cache_dir = args.cache_dir or Path(tempfile.gettempdir()) / 'hnthreads-fetch' / str(args.thread_id)
    snapshot = build_snapshot(args.thread_id, cache_dir, fetched_at, args.refresh, args.offline)
    result = validate_snapshot(snapshot, args.thread_id)
    write_snapshot(snapshot, output)
    assert read_snapshot(output) == snapshot
    print(json.dumps({'status': 'ok', 'output': str(output), **result}, indent=2))


if __name__ == '__main__':
    main()
