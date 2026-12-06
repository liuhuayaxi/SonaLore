"""Content-addressed note snapshots; overwritten Markdown can always be restored."""
import copy
import difflib
import hashlib
import json
import re
from .durable import atomic_json


def _legacy_id(note):
    return hashlib.sha256(str(note.get('summary') or '').encode()).hexdigest()


def version_id(note):
    content = [note.get(key) for key in ('summary', 'review_package', 'source_map')]
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def capture(record, previous):
    if not isinstance(previous, dict) or not previous.get('summary'):
        return
    current = record.metadata.get('ai_note_summary') or {}
    ident = version_id(previous)
    if isinstance(current, dict) and version_id(current) == ident:
        return
    path = record.directory / '.note-history' / (ident + '.json')
    if not path.exists():
        legacy = _legacy_id(previous)
        try:
            if version_id(read_version(record, legacy)) == ident:
                return
        except ValueError:
            pass
        atomic_json(path, copy.deepcopy(previous))


def versions(record):
    result = []
    for path in (record.directory / '.note-history').glob('*.json'):
        try:
            note = json.loads(path.read_text(encoding='utf-8'))
            result.append({'id': path.stem, 'updated_at': note.get('updated_at') or note.get('created_at', ''),
                           'source': note.get('source', ''), 'characters': len(note.get('summary', ''))})
        except (ValueError, OSError, TypeError, AttributeError):
            continue
    return sorted(result, key=lambda item: (item['updated_at'], item['id']), reverse=True)


def read_version(record, ident):
    if not re.fullmatch(r'[a-f0-9]{64}', ident):
        raise ValueError('笔记版本编号无效')
    try:
        note = json.loads((record.directory / '.note-history' / (ident + '.json')).read_text(encoding='utf-8'))
    except (ValueError, OSError):
        raise ValueError('笔记版本不存在或无法读取') from None
    if not isinstance(note, dict) or ident not in (version_id(note), _legacy_id(note)):
        raise ValueError('笔记版本校验失败')
    return note


def difference(before, after):
    # A bounded line diff keeps large notes from blocking the service.
    return '\n'.join(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                        fromfile='历史版本', tofile='当前版本', lineterm=''))[:200_000]
