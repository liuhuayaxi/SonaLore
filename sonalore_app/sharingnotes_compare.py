"""Compare the library with what the site serves: notes, courseware, homework and exam papers.

Reads only. Everything is compared by content, not by what the publisher remembers having sent.
"""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from .homework import BANKS, file_sha, published
from .sharingnotes_export import export_note
from .sharingnotes_publish import BANKS_PATH, PublishError, course_selected


def _get(transport, path):
    status, answer = transport.request('GET', path)
    if status != 200:
        raise PublishError(f'读不到线上的 {path}（HTTP {status}）')
    return answer


def _sets(here, online, label):
    """Differences of two {key: value}, told by ``label(key)``."""
    return ([f'只在本地：{label(key)}' for key in here if key not in online]
            + [f'只在线上：{label(key)}' for key in online if key not in here]
            + [f'内容不同：{label(key)}' for key in here if key in online and here[key] != online[key]])


def compare_notes(transport, sessions, courses, courseware, deleted=()):
    """``sessions``: the recordings with their notes; ``deleted``: notes that were taken offline on purpose."""
    notes, entries, images, links, materials, names, problems = {}, {}, set(), {}, {}, {}, []
    for session in sessions:
        if not course_selected(courses, session.get('category')):
            continue
        try:
            exported = export_note(session)
            if exported is None or exported['note']['id'] in deleted:
                continue
            extra = courseware(exported, session) or {}
        except (OSError, ValueError) as exc:
            problems.append(f"本地读不出：{session.get('title')}（{exc}）")
            continue
        ident = exported['note']['id']
        notes[ident], entries[ident] = exported['note'], exported['catalogEntry']
        names[ident] = f"{exported['catalogEntry']['course']} · {exported['catalogEntry']['title']}"
        images.update(exported['images'])
        materials.update({m['id']: m for m in extra.get('materials') or ()})
        if (extra.get('page_links') or {}).get('sections'):
            links[ident] = extra['page_links']['sections']
    catalog = {entry['id']: entry for entry in _get(transport, '/data/catalog.json')['notes']}
    names = {**{ident: f"{entry['course']} · {entry['title']}" for ident, entry in catalog.items()}, **names}
    both = [ident for ident in notes if ident in catalog]
    with ThreadPoolExecutor(8) as pool:
        served = dict(zip(both, pool.map(lambda ident: _get(transport, '/data/' + catalog[ident]['file']), both)))
    problems += _sets({ident: (notes[ident], entries[ident]) for ident in notes},
                      {ident: (served.get(ident), entry) for ident, entry in catalog.items()}, names.get)
    online_images = {image['sha256'] for image in _get(transport, '/data/publish-manifest.json')['images']}
    problems += _sets(dict.fromkeys(images), dict.fromkeys(online_images), lambda sha: '配图 ' + sha[:12])
    online_links = {ident: entry['sections'] for ident, entry in _get(transport, '/data/page-links.json')['notes'].items() if entry.get('sections')}
    problems += _sets(links, online_links, lambda ident: f'{names.get(ident)} 的课件页对应')
    return {'count': len(notes), 'images': len(images), 'differences': problems}, materials


def compare_materials(transport, used, available):
    """``used``: the courseware of the notes; ``available``: every finished PDF of the published courses."""
    here = {**{m['id']: m for m in available}, **used}
    online = {m['id']: m for m in _get(transport, '/data/resources.json')['pdfs']}
    names = {ident: f"{m['course']} · {m['title']}" for ident, m in {**online, **here}.items()}
    seen = lambda m: [m.get(key) for key in ('title', 'course', 'kind', 'pages', 'source_pages', 'sha256', 'bytes')]
    problems = _sets({ident: seen(m) for ident, m in here.items()}, {ident: seen(m) for ident, m in online.items()},
                     lambda ident: f'{names[ident]}（{ident}）')
    return {'count': len(here), 'differences': problems}


def compare_bank(transport, settings, bank):
    text, files = published(settings, bank)
    rows = {row['id']: row for row in json.loads(text)['questions']}
    there = _get(transport, f'{BANKS_PATH}/{bank}')
    problems = []
    if there['sha256'] != hashlib.sha256(text).hexdigest() and (rows or there['sha256']):  # an empty bank need not be online
        online = {row['id']: row for row in _get(transport, f'{BANKS_PATH}/{bank}/catalog')['questions']} if there['sha256'] else {}
        problems = _sets(rows, online, lambda ident: '{course} · {chapter} · {number}'.format(**(rows.get(ident) or online[ident]))) or ['目录的写法不同']
    here = {address: file_sha(path) for address, path in files.items() if not address.startswith('originals/')}
    problems += [('线上缺少：' if address not in there['files'] else '文件不同：') + address
                 for address, sha in here.items() if there['files'].get(address) != sha]
    return {'count': len(rows), 'images': len(here), 'differences': problems}


def compare(transport, settings, sessions, courses, courseware, deleted, published_in):
    """``published_in``: the courses whose unused courseware is published as well."""
    notes, used = compare_notes(transport, sessions, courses, courseware, deleted)
    available = [material for course in sorted(published_in) if course_selected(courses, course) for material, _ in courseware.materials(course)]
    return {'笔记': notes, '课件': compare_materials(transport, used, available),
            **{name: compare_bank(transport, settings, bank) for bank, name in BANKS.items()}}
