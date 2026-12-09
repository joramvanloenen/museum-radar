"""Identity and retention for project intelligence across both scouts."""

import json
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit

CURATED = 'curated_lead'
RESEARCH = 'research_agent'
PROJECT_STAGES = {'Signal', 'Lead', 'Expected', 'Pre-market', 'Pitch'}
GENERIC_WORDS = set(
    'the and for new museum museums museet gallery exhibition project permanent '
    'design funding construction exhibition redevelopment renovation centre center '
    'site approval approved receives awarded funding plans gallery officially '
    'ny nye til det med som ved fra museer utstilling hovedutstilling'.split()
)


def title_terms(title):
    text = unicodedata.normalize('NFKD', title.casefold())
    text = ''.join(c for c in text if not unicodedata.combining(c))
    return set(re.findall(r'[^\W_]{3,}', text)) - GENERIC_WORDS


def canonical_url(url):
    try:
        parts = urlsplit(url or '')
        host = (parts.hostname or '').removeprefix('www.')
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        if host == 'bing.com' and parts.path == '/news/apiclick':
            target = query.get('url', '')
            if target.startswith(('https://', 'http://')):
                return canonical_url(target)
        if parts.scheme not in {'http', 'https'} or not host:
            return ''
        query = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not k.lower().startswith('utm_') and k.lower() not in {'fbclid', 'gclid'})
        return host + parts.path.rstrip('/') + ('?' + urlencode(query) if query else '')
    except (ValueError, RecursionError):
        return ''


def source_urls(record):
    urls = [record.get('source_url')]
    urls.extend(e.get('source_url') for e in record.get('evidence') or [] if isinstance(e, dict))
    urls.extend(d.get('url') if isinstance(d, dict) else d for d in record.get('documents') or [])
    return {key for url in urls if (key := canonical_url(url))}


def same_project(a, b):
    if a.get('stage') not in PROJECT_STAGES or b.get('stage') not in PROJECT_STAGES:
        return False
    if a.get('project_id') and a['project_id'] == b.get('project_id'):
        return True
    if source_urls(a) & source_urls(b):
        return True
    for a_title in [a.get('title', ''), *a.get('project_aliases', [])]:
        left = title_terms(a_title)
        for b_title in [b.get('title', ''), *b.get('project_aliases', [])]:
            right = title_terms(b_title)
            overlap = left & right
            if len(left) == 1 and left <= right and a_title in a.get('project_aliases', []):
                return True
            if len(right) == 1 and right <= left and b_title in b.get('project_aliases', []):
                return True
            if len(overlap) >= 2 and (left <= right or right <= left or
                                      len(overlap) / len(left | right) >= .65):
                return True
    return False


def record_key(record):
    if record.get('source_key') and record.get('external_id'):
        return record['source_key'], record['external_id']
    return 'id', record.get('id')


def merge_project(previous, incoming):
    # Keep the original identity so local Watch/Reject preferences and links survive.
    if previous.get('source_key') == CURATED:
        return previous
    strongest = max((incoming, previous), key=lambda o: (o.get('confidence', 0), o.get('score', 0)))
    result = {**previous, **strongest}
    for key in ('id', 'project_id', 'external_id', 'watched', 'rejected'):
        if key in previous:
            result[key] = previous[key]
    for field, url_key in (('evidence', 'source_url'), ('documents', 'url')):
        entries = [*(strongest.get(field) or []), *(previous.get(field) or []), *(incoming.get(field) or [])]
        unique = {}
        for entry in entries:
            key = canonical_url(entry.get(url_key) if isinstance(entry, dict) else entry)
            if key:
                unique.setdefault(key, entry)
        if unique:
            result[field] = list(unique.values())[:12]
    return result


def curated_records(data_dir):
    return json.loads((data_dir / 'curated-leads.json').read_text(encoding='utf-8'))


def merge_project_records(existing, incoming, curated):
    """Update research records without discarding projects omitted by a scan."""
    projects = {record_key(o): o for o in curated}
    others = {}
    for record in [*existing, *incoming]:
        key = record_key(record)
        if record.get('source_key') not in {CURATED, RESEARCH}:
            others[key] = record
            continue
        if key in projects:
            projects[key] = merge_project(projects[key], record)
            continue
        duplicate = next((k for k, other in projects.items() if same_project(other, record)), None)
        if duplicate is None:
            projects[key] = record
        else:
            projects[duplicate] = merge_project(projects[duplicate], record)

    # News/RSS copies of a project add no independent record. Official procurement
    # notices retain their own lifecycle, even if they concern the same project.
    return list(projects.values()) + [
        o for o in others.values()
        if o.get('source_key') not in {'search_pitch', 'rss'}
        or not any(same_project(p, o) for p in projects.values())
    ]
