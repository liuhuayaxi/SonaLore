"""In-process mock of the Sharing Notes v1 publish API, for tests and dry runs.

Implements the semantics in sharingnotes-code ``contract/README.md``: blob
registration and verified upload, missing_blobs before switching a note,
idempotent replay of an accepted identical request before the ``expectedVersion`` check,
conditional delete with tombstones. Optionally persisted to a directory.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path

from .durable import atomic_bytes, atomic_json
from .sharingnotes_publish import (
    BANKS_PATH, BLOBS_PATH, CONTRACT_VERSION, DELETE_PATH, MATERIAL_PATH, MATERIALS_PATH, NOTES_PATH, PublishError)

KINDS = {'note': 'application/json', 'manifest': 'application/json', 'image': 'image/png',
         'page': 'image/webp', 'pdf': 'application/pdf'}
SIGNATURES = {'image': (b'\x89PNG\r\n\x1a\n',), 'pdf': (b'%PDF-',), 'page': (b'RIFF',)}
HASH = re.compile(r'^[a-f0-9]{64}$')
NOTE_ID = re.compile(r'^[a-f0-9]{20}$')
DELETE_REQUEST_ID = re.compile(r'[a-f0-9]{32}')
MIRRORED = ['id', 'course', 'title', 'chapter', 'chapters', 'date', 'abstract', 'version', 'wordCount', 'imageCount']


def _response(status, accepted=None, missing=(), error=None, operation='blob', ident=None):
    body = {'contractVersion': CONTRACT_VERSION, 'operation': operation, 'status': status,
            'acceptedVersion': accepted, 'missingBlobs': list(missing)}
    if ident:
        body['id'] = ident
    if error:
        body['error'] = error
    return body


class MockPublishAPI:
    def __init__(self, directory=None, token=None):
        self.directory = Path(directory) if directory else None
        self.token = token
        self.lock = threading.RLock()
        self.notes, self.descriptors, self.tombstones = {}, {}, {}
        self.delete_requests = {}
        self.materials = {}  # those added without a note
        self.banks = {}  # homework and papers, only in memory: bank -> {text, files}
        self.stored = set()
        self.calls = []
        self.drop_next_response = False
        if self.directory and (self.directory / 'state.json').is_file():
            data = json.loads((self.directory / 'state.json').read_text(encoding='utf-8'))
            self.notes, self.descriptors = data['notes'], data['descriptors']
            self.tombstones, self.stored = data['tombstones'], set(data['stored'])
            self.materials = data.get('materials', {})
            if 'deleteRequests' in data:
                self.delete_requests = data['deleteRequests']
            else:
                versions = data.get('deletedVersions', {k: [v] for k, v in self.tombstones.items()})
                self.delete_requests = {k: [[v, None] for v in history] for k, history in versions.items()}

    def _persist(self, kind=None, sha=None, payload=None):
        if not self.directory:
            return
        if payload is not None:
            atomic_bytes(self.directory / 'blobs' / kind / sha, payload)
        atomic_json(self.directory / 'state.json', {'notes': self.notes, 'descriptors': self.descriptors,
                                                    'tombstones': self.tombstones, 'stored': sorted(self.stored),
                                                    'materials': self.materials,
                                                    'deleteRequests': self.delete_requests})

    def visible(self, note_id):
        return (self.notes.get(note_id) or {}).get('note')

    def request(self, method, path, body=b'', content_type='application/json'):
        with self.lock:
            self.calls.append((method, path))
            status, response = self._handle(method, path, body, content_type)
            if self.drop_next_response:
                self.drop_next_response = False
                raise PublishError('模拟：服务端已处理但响应丢失')
            return status, response

    def _handle(self, method, path, body, content_type):
        if path.startswith(BANKS_PATH + '/'):
            return self._bank(method, path[len(BANKS_PATH) + 1:], body)
        if method == 'PUT' and path.startswith(BLOBS_PATH + '/'):
            return self._put(path[len(BLOBS_PATH) + 1:], body, content_type)
        if method == 'GET' and path.startswith(MATERIALS_PATH + '/'):
            known = self._material(path[len(MATERIALS_PATH) + 1:])
            return 200, {'state': 'visible', 'version': known['sha256']} if known else {'state': 'absent'}
        if method != 'POST':
            return 405, _response('rejected', error='method not allowed')
        try:
            message = json.loads(body)
        except ValueError:
            return 400, _response('rejected', error='invalid JSON')
        if not isinstance(message, dict) or message.get('contractVersion') != CONTRACT_VERSION:
            return 400, _response('rejected', error='contractVersion must be 1')
        if path == BLOBS_PATH:
            return self._register(message)
        if path == NOTES_PATH:
            return self._upsert(message)
        if path == DELETE_PATH:
            return self._delete(message)
        if path == MATERIALS_PATH:
            return self._add_material(message)
        if path == MATERIAL_PATH:
            return self._change_material(message)
        return 404, _response('rejected', error='unknown route')

    def _bank(self, method, address, body):
        address, _, replaces = address.partition('?replaces=')
        name, _, rest = address.partition('/')
        bank = self.banks.setdefault(name, {'text': None, 'files': {}})
        online = hashlib.sha256(bank['text']).hexdigest() if bank['text'] else None
        if method == 'GET':
            if rest == 'catalog':
                return (200, json.loads(bank['text'])) if online else (404, {'status': 'rejected'})
            questions = len(json.loads(bank['text'])['questions']) if online else 0
            return 200, {'sha256': online, 'questions': questions,
                         'files': {path: hashlib.sha256(data).hexdigest() for path, data in bank['files'].items()}}
        if rest.startswith('files/'):
            bank['files'][rest[6:]] = body
            return 200, {'status': 'accepted', 'sha256': hashlib.sha256(body).hexdigest()}
        needed = set()
        for row in json.loads(body)['questions']:
            needed |= {asset['path'] for asset in row['attachments']} | ({row['source']['scan']} if row.get('source') else set())
        if replaces != (online or 'none'):
            return 409, {'status': 'conflict', 'sha256': online}
        if needed - set(bank['files']):
            return 409, {'status': 'missing_files', 'missing': sorted(needed - set(bank['files']))}
        bank['text'] = body
        return 200, {'status': 'accepted', 'sha256': hashlib.sha256(body).hexdigest()}

    def _material(self, ident):
        listed = [m for entry in self.notes.values() for m in entry['materials'] if m['id'] == ident]
        return listed[-1] if listed else self.materials.get(ident)

    def _add_material(self, message):
        material = message.get('material')
        if set(message) != {'contractVersion', 'material', 'pageSet'} or not isinstance(material, dict) \
                or material.get('url') != f"/media/pdf-{material.get('sha256')}.pdf":
            return 400, _response('rejected', error='invalid material', operation='backfill_material')
        op = {'operation': 'backfill_material', 'ident': material['id']}
        if self._material(material['id']):
            return 409, _response('conflict', error='Material already exists', **op)
        descriptor = self.descriptors.get(material['sha256'])
        if not descriptor or descriptor['size'] != material['bytes']:
            return 400, _response('rejected', error='unregistered blob reference', **op)
        if material['sha256'] not in self.stored:
            return 409, _response('missing_blobs', missing=[descriptor], **op)
        self.materials[material['id']] = material
        self._persist()
        return 200, _response('accepted', **op)

    def _change_material(self, message):
        ident, material = message['id'], message['material']
        op = {'operation': 'backfill_material', 'ident': ident}
        known = self._material(ident)
        if known == material:
            return 200, _response('accepted', **op)
        if (known or {}).get('sha256') != message['replaces'] or ident not in self.materials:
            return 409, _response('conflict', error='Version precondition failed', **op)
        if material is None:
            del self.materials[ident]
        elif material['sha256'] not in self.stored:
            return 409, _response('missing_blobs', missing=[self.descriptors[material['sha256']]], **op)
        else:
            self.materials[ident] = material
        self._persist()
        return 200, _response('accepted', **op)

    def _register(self, descriptor):
        sha, kind = descriptor.get('sha256'), descriptor.get('kind')
        if not HASH.match(str(sha)) or KINDS.get(kind) != descriptor.get('contentType') \
                or not isinstance(descriptor.get('size'), int) or descriptor['size'] < 0:
            return 400, _response('rejected', error='invalid blob descriptor')
        known = self.descriptors.get(sha)
        if known and known != descriptor:
            return 400, _response('rejected', error='descriptor differs from registered blob')
        self.descriptors[sha] = descriptor
        self._persist()
        if sha in self.stored:
            return 200, _response('accepted')
        return 409, _response('missing_blobs', missing=[descriptor])

    def _put(self, rest, payload, content_type):
        kind, _, sha = rest.partition('/')
        descriptor = self.descriptors.get(sha)
        if not descriptor or descriptor['kind'] != kind:
            return 400, _response('rejected', error='blob not registered')
        if content_type != descriptor['contentType'] or len(payload) != descriptor['size'] \
                or hashlib.sha256(payload).hexdigest() != sha \
                or not payload.startswith(SIGNATURES.get(kind, (b'',))):
            return 400, _response('rejected', error='blob bytes do not match descriptor')
        self.stored.add(sha)
        self._persist(kind, sha, payload)
        return 200, _response('accepted')

    def _check(self, message):
        note, entry, refs = message.get('note'), message.get('catalogEntry'), message.get('references')
        if message.get('operation') != 'upsert_note' or not isinstance(note, dict) or not isinstance(entry, dict) \
                or not isinstance(refs, dict):
            return 'invalid upsert envelope'
        if not NOTE_ID.match(str(note.get('id'))) or not HASH.match(str(note.get('version'))):
            return 'invalid note id/version'
        if any(entry.get(k) != note.get(k) for k in MIRRORED):
            return 'catalogEntry does not mirror note'
        if entry.get('file') != f"notes/{note['id']}-{note['version'][:12]}.json":
            return 'catalogEntry.file mismatch'
        images = note.get('images') or []
        if any(i.get('src') != f"data/images/{i.get('sha256')}.png" for i in images):
            return 'image src/sha mismatch'
        if sorted(refs.get('images') or []) != sorted({i['sha256'] for i in images}):
            return 'references.images differ from note images'
        links = message.get('pageLinks') or {}
        if links.get('version') != note['version']:
            return 'pageLinks.version differs from note.version'
        return None

    def _upsert(self, message):
        note_id = (message.get('note') or {}).get('id') if isinstance(message.get('note'), dict) else None
        op = {'operation': 'upsert_note', 'ident': note_id if NOTE_ID.match(str(note_id)) else None}
        error = self._check(message)
        if error:
            return 400, _response('rejected', error=error, **op)
        refs = [p.get('manifestSha256') for p in message.get('pageSets') or []]
        refs += [sha for key in ('images', 'pages', 'pdfs') for sha in message['references'].get(key) or []]
        if any(sha not in self.descriptors for sha in refs):
            return 400, _response('rejected', error='unregistered blob reference', **op)
        missing = [self.descriptors[sha] for sha in refs if sha not in self.stored]
        if missing:
            return 409, _response('missing_blobs', missing=missing, **op)
        note = message['note']
        entry = self.notes.get(note['id']) or {}
        current = entry.get('note')
        request = hashlib.sha256(json.dumps(message, ensure_ascii=False, sort_keys=True,
                                            separators=(',', ':')).encode()).hexdigest()
        # Replay of an accepted identical request first, then the condition (as the Worker does).
        replay = current and current['version'] == note['version'] and request in entry.get('requests', ())
        if not replay:
            expected = message.get('expectedVersion')
            if (expected is None and current) or (expected is not None and (not current or current['version'] != expected)):
                return 409, _response('conflict', error='expectedVersion does not match the current version', **op)
        requests = entry.get('requests', []) if current and current['version'] == note['version'] else []
        self.notes[note['id']] = {**{k: message[k] for k in ('note', 'catalogEntry', 'references', 'materials',
                                                             'pageLinks', 'pageSets')},
                                  'requests': list(dict.fromkeys([*requests, request]))}
        self.tombstones.pop(note['id'], None)
        self._persist()
        return 200, _response('accepted', accepted=note['version'], **op)

    def _delete(self, message):
        ident, expected = message.get('id'), message.get('expectedVersion')
        request_id = message.get('requestId')
        op = {'operation': 'delete_note', 'ident': ident if NOTE_ID.match(str(ident)) else None}
        if message.get('operation') != 'delete_note' or not NOTE_ID.match(str(ident)) or not HASH.match(str(expected)):
            return 400, _response('rejected', error='invalid delete message', **op)
        if 'requestId' in message and (not isinstance(request_id, str) or not DELETE_REQUEST_ID.fullmatch(request_id)):
            return 400, _response('rejected', error='invalid delete message', **op)
        request = [expected, request_id]
        history = self.delete_requests.get(ident, [])
        current = (self.notes.get(ident) or {}).get('note')
        if not current and self.tombstones.get(ident) == expected and history and history[-1] == request:
            return 200, _response('deleted', **op)
        if current and request in history:
            return 409, _response('conflict', error='Delete predates the current incarnation', **op)
        if not current or current['version'] != expected:
            return 409, _response('conflict', error='expectedVersion does not match the current version', **op)
        self.notes.pop(ident)
        self.tombstones[ident] = expected
        self.delete_requests.setdefault(ident, []).append(request)
        self._persist()
        return 200, _response('deleted', **op)


def serve(directory, port=8799, token='mock-token'):
    """Serve the mock on ``http://127.0.0.1:<port>`` for manual end-to-end runs."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    api, lock = MockPublishAPI(directory), threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            if self.headers.get('Authorization') != 'Bearer ' + token:
                status, response = 401, _response('rejected', error='unauthorized')
            else:
                with lock:
                    status, response = api._handle(self.command, self.path, body, self.headers.get('Content-Type'))
            payload = json.dumps(response, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            print(self.command, self.path, status, response['status'], flush=True)

        do_POST = do_PUT = _serve

        def log_message(self, *args):
            pass

    ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()
