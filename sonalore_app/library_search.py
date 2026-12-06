"""Incremental text index for Chinese substring and multilingual recording search."""
import re
import threading

from .chapters import labels_from_metadata
from .library_query import day_key
from .recording_catalog import file_stamp


class LibrarySearch:
    def __init__(self, store):
        self.store = store
        self.headers = {}
        self.cache = {}
        self.lock = threading.Lock()

    def search(self, query, category='', offset=0, limit=30, chapter='', date=''):
        terms = [term.casefold() for term in query.split() if term][:12]
        if not terms:
            return {'matches': [], 'total': 0}
        with self.lock:
            return self._search(terms, category, offset, limit, chapter, date)

    def _search(self, terms, category, offset, limit, chapter, date):
        from .storage import RecordingRecord, app_settings

        directories = self.store.recording_directories()
        present = set(directories)
        self.headers = {path: entry for path, entry in self.headers.items() if path in present}
        self.cache = {path: entry for path, entry in self.cache.items() if path in present}
        records = {}
        for directory in directories:
            try:
                stamp = (file_stamp(directory / 'session.json'), file_stamp(directory / '课程来源.json'),
                         app_settings.storage_root, app_settings.library_layout)
                cached = self.headers.get(directory)
                if cached is None or cached[0] != stamp:
                    metadata = RecordingRecord.read_metadata(directory)
                    header = {key: str(metadata.get(key) or '') for key in ('title', 'category', 'started_at')}
                    header.update(id=str(metadata['id']), chapters=labels_from_metadata(metadata),
                                  day=day_key(metadata))
                    self.headers[directory] = cached = (stamp, header)
                records[cached[1]['id']] = (directory, *cached)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue

        found = []
        total = 0
        for directory, header_stamp, header in sorted(
                records.values(), key=lambda item: item[2]['started_at'], reverse=True):
            if category and header['category'] != category:
                continue
            if date and header['day'] != date:
                continue
            chapters = header['chapters']
            if chapter and (bool(chapters) if chapter == '__unassigned__' else chapter not in chapters):
                continue
            try:
                stamp = (header_stamp, file_stamp(directory / 'transcript.json'))
                cached = self.cache.get(directory)
                if cached is None or cached[0] != stamp:
                    sections = self._read_sections(directory, header)
                    self.cache[directory] = cached = (stamp, sections)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
            for kind, start, content, folded in cached[1]:
                if not all(term in folded for term in terms):
                    continue
                total += 1
                if total <= offset or len(found) == limit:
                    continue
                at = folded.find(terms[0])
                snippet = re.sub(r'\s+', ' ', content[max(0, at - 60):at + 180])
                found.append({'recording_id': header['id'], 'title': header['title'],
                              'category': header['category'], 'chapter': '；'.join(chapters),
                              'chapters': chapters, 'kind': kind, 'start': start, 'snippet': snippet})
        return {'matches': found, 'total': total, 'offset': offset, 'limit': limit}

    @staticmethod
    def _read_sections(directory, header):
        from .storage import RecordingRecord

        metadata = RecordingRecord.read_metadata(directory)
        note = metadata.get('ai_note_summary') or {}
        sections = [('title', None, str(header['title']) + '\n' + '；'.join(header['chapters'])),
                    ('summary', None, str(note.get('summary') or ''))]
        for segment in RecordingRecord.read_segments(directory):
            raw = str(segment.get('raw') or '')
            corrected = str(segment.get('corrected') or '')
            sections.append(('transcript', float(segment.get('start') or 0),
                             raw + ('\n' + corrected if corrected != raw else '')))
        indexed = []
        for kind, start, content in sections:
            folded = content.casefold()
            indexed.append((kind, start, content, folded if folded != content else content))
        return indexed
