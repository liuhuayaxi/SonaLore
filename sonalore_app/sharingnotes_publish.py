"""Incremental Sharing Notes publishing through the v1 publish API.

Only notes whose published bytes changed are sent: each upsert is built
locally, fingerprinted, and skipped when it equals the last accepted one.
Missing image blobs reported by the API are registered and uploaded, then the
upsert is replayed. Contract: sharingnotes-code ``contract/README.md``.

Configuration (environment wins over ``<PRIVATE_ROOT>/sharingnotes-publish/config.json``):
``SHARINGNOTES_PUBLISH_URL``, ``SHARINGNOTES_PUBLISH_TOKEN`` and
``SHARINGNOTES_PUBLISH_COURSES`` (comma separated; ``*`` selects all courses; empty publishes nothing).
``SHARINGNOTES_PUBLISH_MATERIALS`` or ``"materials"``: ``notes`` (default) sends only the courseware that
published notes use; ``all`` sends every finished AI PDF of the courses that have a published note.
For the official site on macOS, a missing token is read from the shared Keychain item.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .durable import atomic_json
from .paths import PRIVATE_ROOT
from . import section_pages as sp
from .sharingnotes_export import export_note

CONTRACT_VERSION = 1
STATE_DIR = PRIVATE_ROOT / 'sharingnotes-publish'
OFFICIAL_PUBLISH_URL = 'https://coursenote.dczxyy.uk'
KEYCHAIN_SERVICE = 'uk.dczxyy.coursenote.publish'
KEYCHAIN_ACCOUNT = 'sharingnotes'
NOTES_PATH = '/api/publish/v1/notes'
DELETE_PATH = '/api/publish/v1/notes/delete'
BLOBS_PATH = '/api/publish/v1/blobs'
MATERIALS_PATH = '/api/publish/v1/backfill/materials'
MATERIAL_PATH = '/api/publish/v1/materials'  # another version of one that is online
BANKS_PATH = '/api/publish/v1/banks'
MAX_REPLAYS = 3
BLOB_CONCURRENCY = 8
UPLOAD_CHUNK = 256 * 1024
UPLOAD_ANSWER = 300  # seconds for the server to take in and store what has been sent
LARGE_BLOB = 8 * 1024 * 1024
PDF_LIMIT = 100 * 1024 * 1024  # what the server takes in one request


class PublishError(RuntimeError):
    """Transport or protocol failure; the session stays pending."""


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_keychain_token():
    if sys.platform != 'darwin':
        return ''
    try:
        result = subprocess.run(
            ['/usr/bin/security', 'find-generic-password',
             '-s', KEYCHAIN_SERVICE, '-a', KEYCHAIN_ACCOUNT, '-w'],
            capture_output=True, text=True, check=False, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return ''
    token = result.stdout.rstrip('\r\n')
    return token if result.returncode == 0 and token and not any(c.isspace() for c in token) else ''


class PublishConfig:
    def __init__(self, url='', token='', courses=(), materials='notes'):
        self.url = str(url or '').strip().rstrip('/')
        self.token = str(token or '').strip()
        self.all_materials = str(materials or '').strip() == 'all'
        self._uses_keychain = False
        self.courses = [c for c in (str(v).strip() for v in courses) if c]
        if self.url:
            parsed = urlsplit(self.url)
            loopback = parsed.hostname in {'127.0.0.1', 'localhost', '::1'}
            if parsed.scheme not in {'https', 'http'} or (parsed.scheme == 'http' and not loopback) \
                    or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError('发布接口必须是 HTTPS 地址（本机调试可用 http://127.0.0.1）')

    @property
    def configured(self):
        return bool(self.url and self.token and self.courses)

    @classmethod
    def load(cls, path=None, *, read_keychain=True):
        path = Path(path or STATE_DIR / 'config.json')
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            saved = saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            saved = {}
        courses = os.environ.get('SHARINGNOTES_PUBLISH_COURSES')
        courses = [c for c in courses.split(',')] if courses is not None else saved.get('courses') or []
        token = (os.environ.get('SHARINGNOTES_PUBLISH_TOKEN') or '').strip() or saved.get('token')
        config = cls(os.environ.get('SHARINGNOTES_PUBLISH_URL') or saved.get('url'), token, courses,
                     os.environ.get('SHARINGNOTES_PUBLISH_MATERIALS') or saved.get('materials'))
        if read_keychain:
            config.load_keychain()
        return config

    @property
    def needs_keychain(self):
        return not self.token and sys.platform == 'darwin' and self.url == OFFICIAL_PUBLISH_URL

    def load_keychain(self):
        if self.needs_keychain:
            self.token = _read_keychain_token()
            self._uses_keychain = bool(self.token)

    def transport(self):
        return HttpTransport(self.url, self.token, allow_redirects=not self._uses_keychain)


class _NoPublishRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class HttpTransport:
    """``request(method, path, body, content_type) -> (status, json)`` over HTTPS."""

    def __init__(self, base_url, token, timeout=60, *, allow_redirects=True):
        self.base_url, self.token, self.timeout = base_url.rstrip('/'), token, timeout
        self._allow_redirects = bool(allow_redirects)
        self._opener = None if allow_redirects else urllib.request.build_opener(_NoPublishRedirect())
        pool = max(16, BLOB_CONCURRENCY * 2)
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=self._allow_redirects,
            limits=httpx.Limits(max_connections=pool, max_keepalive_connections=pool),
            headers={
                'Authorization': 'Bearer ' + self.token,
                'Accept': 'application/json',
                'User-Agent': 'SonaLore-sharingnotes-publisher/1',
            },
        )

    def close(self):
        self._client.close()

    def _pieces(self, body):
        """A body given to TLS as a whole must be gone within one timeout, however
        large it is. In pieces the timeout only ends an upload that has stopped."""
        if len(body) <= UPLOAD_CHUNK:
            return body, {}, httpx.USE_CLIENT_DEFAULT
        return ((body[at:at + UPLOAD_CHUNK] for at in range(0, len(body), UPLOAD_CHUNK)),
                {'Content-Length': str(len(body))}, httpx.Timeout(self.timeout, read=max(self.timeout, UPLOAD_ANSWER)))

    def request(self, method, path, body=b'', content_type='application/json'):
        content, headers, timeout = self._pieces(body or b'')
        try:
            response = self._client.request(
                method, self.base_url + path, content=content,
                headers={'Content-Type': content_type, **headers}, timeout=timeout,
            )
        # RuntimeError: the client was closed because the server is going to sleep.
        except (httpx.HTTPError, OSError, ValueError, RuntimeError) as exc:
            raise PublishError(f'发布接口不可达：{exc}') from None
        status = response.status_code
        try:
            data = json.loads(response.content or b'{}')
        except ValueError:
            if status >= 400:
                if status in (401, 403):
                    raise PublishError(f'发布令牌无效或无权限（HTTP {status}）') from None
                raise PublishError(f'发布接口返回 HTTP {status}') from None
            if 300 <= status < 400:
                return status, {}
            raise PublishError('发布接口不可达：响应 JSON 格式无效') from None
        return status, data


def empty_page_links(version):
    return {'version': version, 'sections': [], 'materials': []}


def build_upsert(exported, expected_version=None, materials=None, page_links=None, page_sets=None,
                 pdfs=None, pages=None):
    """The upsert-note message. Courseware (materials, page links, page sets)
    is supplied by the courseware publisher; without it the note carries the
    contract's empty mapping."""
    note = exported['note']
    return {
        'contractVersion': CONTRACT_VERSION, 'operation': 'upsert_note',
        'expectedVersion': expected_version,
        'note': note, 'catalogEntry': exported['catalogEntry'],
        'references': {'images': list(dict.fromkeys(image['sha256'] for image in note['images'])),
                       'pages': list(pages or []), 'pdfs': list(pdfs or [])},
        'materials': list(materials or []),
        'pageLinks': page_links or empty_page_links(note['version']),
        'pageSets': list(page_sets or []),
    }


def fingerprint(message):
    """Content identity of an upsert, independent of its concurrency condition."""
    body = {k: v for k, v in message.items() if k != 'expectedVersion'}
    return _sha(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode())


def state_path(url):
    """One checkpoint file per publish server: versions from one server mean nothing to another."""
    return STATE_DIR / f'state-{_sha(str(url or "").rstrip("/").encode())[:16]}.json'


class PublishState:
    """``notes[note_id]`` = last accepted version/fingerprint (or a deletion
    marker); ``pending`` = session ids awaiting publication.

    Notes and sessions are written only while a publisher holds the process
    lock. Pending ids live in their own file under a short lock so a save
    notification never writes stale checkpoints; each mark gets a fresh token
    so a save during publication keeps the id pending.
    """

    def __init__(self, path=None):
        self.path = Path(path or STATE_DIR / 'state.json')
        self.pending_path = self.path.with_name(self.path.stem + '.pending.json')
        self.lock = threading.RLock()
        self.notes, self.sessions, self.marks = {}, {}, {}
        self.materials = {}  # courseware no note uses: id -> {sha256, status}
        self.blobs = set()  # "kind/sha256" the server confirmed it stores
        self.reload()

    @property
    def pending(self):
        return list(self.marks)

    def _read_marks(self):
        try:
            data = json.loads(self.pending_path.read_text(encoding='utf-8')).get('pending')
        except (OSError, ValueError, AttributeError):
            data = None
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def _write_marks(self, marks):
        self.pending_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_json(self.pending_path, {'pending': marks})
        self.marks = marks

    def reload(self):
        """Re-read the files (another publisher may have written them)."""
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
        with self.lock:
            self.notes = data.get('notes') if isinstance(data.get('notes'), dict) else {}
            self.sessions = data.get('sessions') if isinstance(data.get('sessions'), dict) else {}
            self.materials = data.get('materials') if isinstance(data.get('materials'), dict) else {}
            self.blobs = set(data.get('blobs') or []) if isinstance(data.get('blobs'), list) else set()
            with _process_lock(self.pending_path):
                self.marks = self._read_marks()

    def save(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic_json(self.path, {'notes': self.notes, 'sessions': self.sessions, 'materials': self.materials,
                                    'blobs': sorted(self.blobs)})

    def mark(self, session_ids):
        with self.lock, _process_lock(self.pending_path):
            marks = self._read_marks()
            for ident in session_ids:
                marks.pop(str(ident), None)
                marks[str(ident)] = os.urandom(8).hex()
            self._write_marks(marks)

    def token(self, session_id):
        with self.lock:
            return self.marks.get(str(session_id))

    def done(self, session_id, token=None):
        """Clear a pending id unless it was marked again after ``token`` was read."""
        with self.lock, _process_lock(self.pending_path):
            marks = self._read_marks()
            current = marks.get(str(session_id))
            if current is not None and current == token:
                del marks[str(session_id)]
                self._write_marks(marks)
            else:
                self.marks = marks


@contextlib.contextmanager
def _process_lock(path):
    """One publisher at a time per state file (the app and a manual run)."""
    from .platform_support import exclusive_lock
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with exclusive_lock(path.with_suffix('.lock')):
        yield


def course_selected(courses, category):
    name = str(category or '')
    return bool(name) and ('*' in courses or name in courses)


class Publisher:
    def __init__(self, transport, courses, state=None, courseware=None):
        self.transport = transport
        self.courses = set(courses)
        self.state = state or PublishState()
        # Optional hook: exported -> dict of build_upsert courseware kwargs plus
        # ``blobs`` {sha256: (kind, content_type, bytes)} for PDFs/pages/manifests.
        self.courseware = courseware
        self._large = threading.Lock()  # one large file at a time: they share the line, and the memory

    def _record(self, session_id, **fields):
        with self.state.lock:
            self.state.sessions[session_id] = {**fields, 'at': _now()}
            self.state.save()

    def _call(self, path, message):
        body = json.dumps(message, ensure_ascii=False, separators=(',', ':')).encode()
        status, response = self.transport.request('POST', path, body)
        if not isinstance(response, dict) or response.get('contractVersion') != CONTRACT_VERSION:
            raise PublishError(f'发布接口响应无效（HTTP {status}）')
        if status in (401, 403):
            raise PublishError(response.get('error') or f'发布令牌无效或无权限（HTTP {status}）')
        if status >= 500:
            raise PublishError(response.get('error') or f'发布接口返回 HTTP {status}')
        return response

    def _descriptor(self, sha, blobs):
        if sha not in blobs:
            raise PublishError(f'服务端缺少本机没有的资源 {str(sha)[:12]}')
        kind, content_type, payload = blobs[sha]
        size = payload.stat().st_size if isinstance(payload, Path) else len(payload)
        return {'contractVersion': CONTRACT_VERSION, 'sha256': sha, 'kind': kind,
                'contentType': content_type, 'size': size}, payload

    def _put(self, descriptor, payload):
        path = f"{BLOBS_PATH}/{descriptor['kind']}/{descriptor['sha256']}"
        with self._large if descriptor['size'] > LARGE_BLOB else contextlib.nullcontext():
            if isinstance(payload, Path):  # courseware is read only when the server lacks it
                payload = payload.read_bytes()
                if hashlib.sha256(payload).hexdigest() != descriptor['sha256']:
                    raise PublishError(f"{descriptor['kind']} 文件在发布时被修改，下次再发布")
            status, response = self.transport.request('PUT', path, payload, descriptor['contentType'])
        if status >= 300 or not isinstance(response, dict) or response.get('status') != 'accepted':
            error = response.get('error') if isinstance(response, dict) else None
            raise PublishError(error or f"上传 {descriptor['kind']} 失败（HTTP {status}）")
        with self.state.lock:
            self.state.blobs.add(f"{descriptor['kind']}/{descriptor['sha256']}")

    def _ensure_blob(self, sha, blobs):
        """Register a referenced blob; upload its bytes only if the server lacks them."""
        descriptor, payload = self._descriptor(sha, blobs)
        key = f"{descriptor['kind']}/{sha}"
        with self.state.lock:
            if key in self.state.blobs:
                return None  # confirmed earlier; skipped
        response = self._call(BLOBS_PATH, descriptor)
        if response.get('status') == 'missing_blobs':
            self._put(descriptor, payload)
        elif response.get('status') != 'accepted':
            raise PublishError(response.get('error') or f'登记资源失败：{response.get("status")}')
        with self.state.lock:
            self.state.blobs.add(key)
        return response.get('status') == 'missing_blobs'

    @staticmethod
    def _run_blob_batch(items, worker):
        items = list(items)
        if not items:
            return []
        if len(items) == 1 or BLOB_CONCURRENCY <= 1:
            return [worker(item) for item in items]
        with ThreadPoolExecutor(max_workers=min(BLOB_CONCURRENCY, len(items))) as executor:
            futures = [executor.submit(worker, item) for item in items]
            try:
                return [future.result() for future in futures]
            except BaseException:
                for future in futures:
                    future.cancel()
                raise

    def _ensure_blobs(self, shas, blobs):
        """Ensure referenced blobs exist on the server; returns (uploaded_count, cached_shas)."""
        uncached, cached = [], []
        with self.state.lock:
            known = self.state.blobs
            for sha in shas:
                descriptor, _ = self._descriptor(sha, blobs)
                if f"{descriptor['kind']}/{sha}" in known:
                    cached.append(sha)
                else:
                    uncached.append(sha)
        results = self._run_blob_batch(uncached, lambda sha: self._ensure_blob(sha, blobs))
        return sum(bool(value) for value in results), cached

    def _upload_missing(self, missing, blobs):
        prepared = []
        for item in missing or []:
            descriptor, payload = self._descriptor(item.get('sha256'), blobs)
            if any(item.get(k) != v for k, v in descriptor.items()):
                raise PublishError(f"服务端登记的 {descriptor['kind']} 资源描述与本机字节不一致")
            prepared.append((descriptor, payload))
        self._run_blob_batch(prepared, lambda pair: self._put(*pair))
        return len(prepared)

    def _dependents(self, note_id, materials):
        """Sessions of other published notes that list one of these materials with an older PDF."""
        current = {m['id']: m['sha256'] for m in materials}
        found = []
        for other, entry in self.state.notes.items():
            if other == note_id or entry.get('deleted') or not entry.get('session'):
                continue
            if any(mid in current and sha != current[mid] for mid, sha in (entry.get('materials') or {}).items()):
                found.append(entry['session'])
        return found

    def publish_session(self, session, read_asset=None, force=False):
        """Publish one recording's note if it changed. Never raises for
        content problems: they are recorded and returned as a status."""
        session_id = str(session.get('id') or '')
        if not course_selected(self.courses, session.get('category')):
            return {'session': session_id, 'status': 'skipped_course'}
        try:
            exported = export_note(session, read_asset)
        except ValueError as exc:
            self._record(session_id, status='invalid', error=str(exc)[:400])
            return {'session': session_id, 'status': 'invalid', 'error': str(exc)}
        if exported is None:
            return {'session': session_id, 'status': 'skipped_unpublishable'}
        note = exported['note']
        blobs = {sha: ('image', 'image/png', data) for sha, data in exported['images'].items()}
        try:
            extra = dict(self.courseware(exported, session) or {}) if self.courseware else {}
        except ValueError as exc:
            self._record(session_id, status='invalid', error=str(exc)[:400])
            return {'session': session_id, 'status': 'invalid', 'error': str(exc)}
        except OSError as exc:
            raise PublishError(f'读取课件失败：{exc}') from None
        blobs.update(extra.pop('blobs', {}) or {})
        large = [m['title'] for m in extra.get('materials') or () if m['bytes'] > PDF_LIMIT]
        if large:  # refused however often it is sent; say what has to be done instead of trying again
            error = f"课件 {'、'.join(large)} 超过 100 MB，压缩后才能发布"
            self._record(session_id, status='invalid', error=error[:400])
            return {'session': session_id, 'status': 'invalid', 'error': error}
        previous = self.state.notes.get(note['id']) or {}
        if previous.get('deleted') and not force:
            return {'session': session_id, 'id': note['id'], 'status': 'skipped_deleted'}
        message = build_upsert(exported, previous.get('version'), **extra)
        stamp = fingerprint(message)
        if not force and previous.get('fingerprint') == stamp:
            return {'session': session_id, 'id': note['id'], 'status': 'unchanged'}
        uploaded, cached = self._ensure_blobs(blobs, blobs)
        for _ in range(MAX_REPLAYS + 1):
            response = self._call(NOTES_PATH, message)
            status = response.get('status')
            if status == 'rejected' and cached:
                # The server forgot blobs we skipped registering (e.g. a reset): register them now.
                with self.state.lock:
                    self.state.blobs.difference_update(f'{blobs[sha][0]}/{sha}' for sha in cached)
                more, _ = self._ensure_blobs(cached, blobs)
                uploaded += more
                cached = []
                continue
            if status == 'missing_blobs':
                uploaded += self._upload_missing(response.get('missingBlobs'), blobs)
                continue
            break
        else:
            raise PublishError('上传缺失资源后服务端仍报告缺失')
        if status == 'accepted' and response.get('acceptedVersion') == note['version']:
            with self.state.lock:
                self.state.notes[note['id']] = {'session': session_id, 'version': note['version'],
                                                'fingerprint': stamp, 'file': exported['catalogEntry']['file'],
                                                'materials': {m['id']: m['sha256'] for m in message['materials']},
                                                'publishedAt': _now()}
                # A shared material's PDF changed: notes still mapped to the old PDF follow it.
                requeue = self._dependents(note['id'], message['materials'])
            if requeue:
                self.state.mark(requeue)
            self._record(session_id, status='accepted', id=note['id'], version=note['version'])
            return {'session': session_id, 'id': note['id'], 'status': 'accepted', 'version': note['version'],
                    'replaced': previous.get('version'), 'uploadedBlobs': uploaded, 'requeued': requeue}
        # conflict/rejected: someone else changed the note, or the payload is
        # invalid. Not retried automatically; a person decides.
        error = str(response.get('error') or status)[:400]
        self._record(session_id, status=status or 'invalid_response', id=note['id'], error=error)
        return {'session': session_id, 'id': note['id'], 'status': status, 'error': error}

    def delete_note(self, note_id, expected_version, *, request_id=None):
        """Explicit removal only: a session missing locally is never deleted."""
        with _process_lock(self.state.path):
            self.state.reload()
            message = {'contractVersion': CONTRACT_VERSION, 'operation': 'delete_note',
                       'id': note_id, 'expectedVersion': expected_version}
            if request_id is not None:
                message['requestId'] = request_id
            response = self._call(DELETE_PATH, message)
            if response.get('status') == 'deleted':
                # Keep a marker so reconciliation does not republish it; --force does.
                with self.state.lock:
                    self.state.notes[note_id] = {'deleted': True, 'version': None, 'deletedAt': _now()}
                    self.state.save()
        return response

    def sync(self, sessions, read_asset=None, force=False, loader=None):
        """Publish ``(session_id, loader)`` pairs; transport failures keep ids pending.
        With ``loader(session_id)``, notes requeued because a shared PDF changed
        are published in the same run."""
        with _process_lock(self.state.path):
            self.state.reload()
            results = self._sync(sessions, read_asset, force)
            done = {str(ident) for ident, _ in sessions}
            for _ in range(MAX_REPLAYS if loader else 0):
                follow = [i for r in results for i in r.get('requeued') or () if i not in done]
                follow = list(dict.fromkeys(follow))
                if not follow:
                    break
                done.update(follow)
                results += self._sync([(i, loader(i)) for i in follow], read_asset, False)
            return results

    def publish_materials(self, courses):
        """Send the finished AI PDFs of these courses that no published note uses:
        nobody else does. Those a note uses go along with it, in newer versions too."""
        if not self.courseware:
            return []
        with _process_lock(self.state.path):
            self.state.reload()
            with self.state.lock:
                used = {ident for entry in self.state.notes.values() if not entry.get('deleted')
                        for ident in entry.get('materials') or ()}
            results = []
            for course in sorted(course for course in courses if course_selected(self.courses, course)):
                try:
                    available = self.courseware.materials(course)
                except (OSError, ValueError) as exc:
                    results.append({'course': course, 'status': 'retry', 'error': f'读取课件失败：{exc}'[:400]})
                    continue
                for material, path in available:
                    before = self.state.materials.get(material['id']) or {}
                    stamp = _sha(json.dumps({k: v for k, v in material.items() if k != 'updatedAt'}, ensure_ascii=False, sort_keys=True).encode())
                    if material['id'] in used or before.get('stamp') == stamp and before.get('status') in {'online', 'accepted', 'too_large'}:
                        continue
                    try:
                        answer = self._publish_material(material, path)
                    except PublishError as exc:
                        results.append({'material': material['title'], 'status': 'retry', 'error': str(exc)[:400]})
                        continue
                    with self.state.lock:
                        self.state.materials[material['id']] = {'sha256': material['sha256'], 'stamp': stamp, 'at': _now(), **answer}
                        self.state.save()
                    if answer['status'] != 'online':
                        results.append({'material': material['title'], **answer})
            return results

    def _publish_material(self, material, path):
        """Add it, or put it in the place of the version that is online."""
        status, known = self.transport.request('GET', f"{MATERIALS_PATH}/{material['id']}")
        if status >= 400 or not isinstance(known, dict) or known.get('state') not in {'visible', 'absent'}:
            raise PublishError(f'查询课件失败（HTTP {status}）')
        if material['bytes'] > PDF_LIMIT:
            return {'status': 'too_large', 'error': '超过 100 MB，压缩后才能发布'}
        blobs = {material['sha256']: ('pdf', 'application/pdf', path)}
        if known['state'] == 'visible':
            route = MATERIAL_PATH
            message = {'contractVersion': CONTRACT_VERSION, 'id': material['id'], 'replaces': known['version'], 'material': material}
        else:
            route, message = MATERIALS_PATH, {'contractVersion': CONTRACT_VERSION, 'material': material, 'pageSet': None}
        self._ensure_blobs(blobs, blobs)
        for _ in range(MAX_REPLAYS):
            response = self._call(route, message)
            if response.get('status') != 'missing_blobs':
                break
            self._upload_missing(response.get('missingBlobs'), blobs)
        if response.get('status') == 'accepted':
            return {'status': 'online' if known.get('version') == material['sha256'] else 'accepted'}
        if response.get('status') in {'missing_blobs', 'conflict'}:  # somebody else has just added it: look again
            raise PublishError(response.get('error') or '上传缺失资源后服务端仍报告缺失')
        return {'status': str(response.get('status') or 'invalid_response'), 'error': str(response.get('error') or '')[:400]}

    def remove_material(self, material_id):
        """Take courseware offline that no note uses. Only when somebody asks for it: a file that is
        missing here is no reason."""
        with _process_lock(self.state.path):
            self.state.reload()
            status, known = self.transport.request('GET', f'{MATERIALS_PATH}/{material_id}')
            if status >= 400 or known.get('state') == 'absent':
                return {'status': 'absent'}
            response = self._call(MATERIAL_PATH, {'contractVersion': CONTRACT_VERSION, 'id': material_id, 'replaces': known['version'], 'material': None})
            if response.get('status') == 'accepted':
                with self.state.lock:
                    self.state.materials.pop(material_id, None)
                    self.state.save()
                return {'status': 'removed'}
            return {'status': str(response.get('status')), 'error': str(response.get('error') or '')[:400]}

    def _sync(self, sessions, read_asset, force):
        results = []
        for session_id, load in sessions:
            token = self.state.token(session_id)
            try:
                session = load()
            except Exception as exc:  # noqa: BLE001 - a broken recording must not stop the queue
                results.append({'session': session_id, 'status': 'unreadable', 'error': str(exc)[:400]})
                self.state.done(session_id, token)
                continue
            if session is None:
                results.append({'session': session_id, 'status': 'missing'})
                self.state.done(session_id, token)
                continue
            try:
                results.append(self.publish_session(session, read_asset, force=force))
            except PublishError as exc:
                results.append({'session': session_id, 'status': 'retry', 'error': str(exc)[:400]})
                if token is None:  # reached by a full reconcile: keep it for the retry
                    self.state.mark([session_id])
                continue
            except Exception as exc:  # noqa: BLE001 - one bad note must not block the queue
                self._record(session_id, status='error', error=str(exc)[:400])
                results.append({'session': session_id, 'status': 'error', 'error': str(exc)[:400]})
            self.state.done(session_id, token)
        return results


def store_loader(store, session_id):
    def load():
        record = store.find(session_id)
        return None if record is None else record.public()
    return load


def published_courses(store, state):
    """Courses with a note online. ``*`` may select courses that nobody has decided to publish yet."""
    live = {entry.get('session') for entry in state.notes.values() if not entry.get('deleted')}
    courses = {record.metadata.get('category') for record in store.iter_records() if record.id in live}
    return {course for course in courses if course}


def session_ids_for_paths(paths):
    """Recording ids touched by changed paths (the ``session.json`` beside them)."""
    found = []
    for raw in paths or ():
        path = Path(raw)
        for candidate in (path, path / 'session.json', path.parent / 'session.json'):
            if candidate.name == 'session.json' and candidate.is_file():
                try:
                    ident = json.loads(candidate.read_text(encoding='utf-8')).get('id')
                except (OSError, ValueError, AttributeError):
                    break
                if ident:
                    found.append(str(ident))
                break
    return list(dict.fromkeys(found))


class AutoPublisher:
    """Publishes changed notes in the background while the server runs.

    Library change notifications mark recordings pending (persisted, so a
    restart resumes); a full reconcile runs at start and every
    ``reconcile_interval`` seconds, which costs no network for unchanged notes.
    Homework and exam papers (``questions``: the settings of their library) go
    out beside the notes, so that nobody waits for a long run of those; for
    them a full reconcile also looks at what is online.
    """

    def __init__(self, store, config=None, transport=None, state=None, debounce=5, retry=60,
                 reconcile_interval=6 * 3600, courseware=None, startup_delay=0, questions=None):
        self.store, self.config, self.courseware, self.questions = store, config, courseware, questions
        self.transport, self.state = transport, state
        self.debounce, self.retry, self.reconcile_interval = debounce, retry, reconcile_interval
        self.startup_delay = startup_delay
        self.running = self.backing_off = False
        self.all_materials = False
        self.task = None
        self.publisher = None
        self.last = {}
        self.full = False
        self.materials = False  # courseware that no note uses is to be looked through
        self.questions_due = self.questions_running = self.questions_backing_off = False
        self.question_task = None
        self.question_results = {}  # bank -> how its last publication went

    @property
    def busy(self):
        """Publishing now or about to. Standby must wait: the worker thread outlives its task."""
        if self.publisher is None or self.task is None or self.task.done():
            return False
        return (self.running or self.full or (bool(self.publisher.state.marks) or self.materials) and not self.backing_off
                or self.questions_running or self.questions_due and not self.questions_backing_off)

    def mark(self, paths=None):
        if self.publisher is None:
            return
        if paths is None:
            self.full = self.questions_due = True
            return
        if any(Path(raw).name == 'asset.json' for raw in paths):
            self.full = True  # a course file changed; fingerprints find the notes it affects
        if any(Path(raw).name == 'question.json' for raw in paths):
            self.questions_due = True
        ids = session_ids_for_paths(paths)
        ids += [Path(raw).stem for raw in paths
                if Path(raw).suffix == '.json' and Path(raw).parent == sp.LINKS]
        if ids:
            self.publisher.state.mark(list(dict.fromkeys(ids)))

    def _all_ids(self):
        return [record.id for record in self.store.iter_records()]

    def question_state(self):
        return {'enabled': self.publisher is not None, 'waiting': self.questions_due or self.questions_running, 'banks': self.question_results}

    def _publish_questions(self):
        from .sharingnotes_questions import publish_questions
        self.questions_due = False
        results = publish_questions(self.publisher, self.questions)
        self.question_results = {result['bank']: result for result in results}
        self.questions_due |= any(result['status'] == 'retry' for result in results)
        return results

    def run_once(self):
        ids = list(self.publisher.state.pending)
        if self.full:
            self.full = False
            self.materials = self.all_materials
            ids = list(dict.fromkeys([*ids, *self._all_ids()]))
        results = self.publisher.sync([(i, store_loader(self.store, i)) for i in ids],
                                      loader=lambda i: store_loader(self.store, i))
        if self.materials:
            self.materials = False
            extra = self.publisher.publish_materials(published_courses(self.store, self.publisher.state))
            self.materials = any(r['status'] == 'retry' for r in extra)
            results += extra
        changed = [r for r in results if r['status'] not in {'unchanged', 'skipped_course', 'skipped_unpublishable', 'skipped_deleted'}]
        self.last = {'at': _now(), 'checked': len(results), 'results': changed[-50:]}
        return results

    async def start(self):
        if self.task:
            return False
        config = self.config or PublishConfig.load(read_keychain=False)
        if config.configured:
            self._activate(config)
            self.task = asyncio.create_task(self.run())
        elif self.config is None and config.courses and config.needs_keychain:
            self.task = asyncio.create_task(self._start_with_keychain(config))
        else:
            return False
        return True

    async def _start_with_keychain(self, config):
        await asyncio.to_thread(config.load_keychain)
        if config.configured:
            self._activate(config)
            await self.run()

    def _activate(self, config):
        from .background_wakeup import library_changes
        self.publisher = Publisher(self.transport or config.transport(),
                                   config.courses, self.state or PublishState(state_path(config.url)),
                                   courseware=self.courseware)
        library_changes.callbacks.add(self.mark)
        self.all_materials = config.all_materials
        self.full = True
        if self.questions:
            self.question_task = asyncio.create_task(self.run_questions())

    async def run_questions(self):
        from .background_wakeup import library_changes
        await asyncio.sleep(self.startup_delay)
        reconcile = 0
        while True:
            version = library_changes.version
            if time.monotonic() >= reconcile:
                self.questions_due = True
                reconcile = time.monotonic() + self.reconcile_interval
            if self.questions_due:
                self.questions_running = True
                try:
                    await asyncio.to_thread(self._publish_questions)
                except Exception as exc:  # noqa: BLE001 - keep the server healthy
                    self.questions_due = True
                    self.last = {'at': _now(), 'error': str(exc)[:400]}
                finally:
                    self.questions_running = False
                if any(result['status'] == 'retry' for result in self.question_results.values()):
                    self.questions_backing_off = True
                    await asyncio.sleep(self.retry)
                    self.questions_backing_off = False
                    continue
            await library_changes.wait(version, max(0, reconcile - time.monotonic()))
            await asyncio.sleep(self.debounce)

    async def run(self):
        from .background_wakeup import library_changes
        next_reconcile = time.monotonic() + self.reconcile_interval
        # The full check competes for the interpreter; answer the page that woke us first.
        await asyncio.sleep(self.startup_delay)
        while True:
            version = library_changes.version
            if time.monotonic() >= next_reconcile:
                self.full = True
                next_reconcile = time.monotonic() + self.reconcile_interval
            if self.full or self.materials or self.publisher.state.pending:
                self.running = True
                try:
                    results = await asyncio.to_thread(self.run_once)
                except Exception as exc:  # noqa: BLE001 - keep the server healthy
                    results = [{'status': 'retry', 'error': str(exc)[:400]}]
                    self.last = {'at': _now(), 'error': str(exc)[:400]}
                finally:
                    self.running = False
                if any(r['status'] == 'retry' for r in results):
                    # Standby may start now; the next wake checks everything again.
                    self.backing_off = True
                    await asyncio.sleep(self.retry)
                    self.backing_off = False
                    continue
            await library_changes.wait(version, max(0, next_reconcile - time.monotonic()))
            await asyncio.sleep(self.debounce)  # coalesce saves of one edit

    async def close(self):
        from .background_wakeup import library_changes
        library_changes.callbacks.discard(self.mark)
        tasks = [task for task in (self.task, self.question_task) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.task = self.question_task = None
        close_transport = getattr(getattr(self.publisher, 'transport', None), 'close', None)
        if callable(close_transport):
            close_transport()
