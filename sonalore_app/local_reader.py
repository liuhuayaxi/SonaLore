"""Serve the Sharing Notes reader from SonaLore's local library."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timezone
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask

from .chapters import public_chapters
from .courseware_publish import pages_current
from .homework import ID as QUESTION_ID, TYPES, directory as homework_dir, read_question
from .library_query import conditional
from .recording_catalog import recording_stamp
from .review_materials import safe_path
from .sharingnotes_courseware import CoursewareSource
from .sharingnotes_export import export_note, NOTE_IMAGE
from .sharingnotes_publish import STATE_DIR as PUBLISH_STATE

logger = logging.getLogger(__name__)
PREFIX = '/sharingnotes'
LOCAL_HOSTS = {'127.0.0.1', 'localhost', '::1'}
PNG_PATH = re.compile(r'images/([a-f0-9]{64})\.png')
PDF_PATH = re.compile(r'pdf-([a-f0-9]{64})\.pdf')
PAGE_PATH = re.compile(r'pages/([a-f0-9]{64})/(manifest\.json|t?[1-9]\d*\.webp)')
NOTE_PATH = re.compile(r'notes/[a-f0-9]{20}-[a-f0-9]{12}\.json')
FORWARD = {'accept', 'content-length', 'content-type', 'origin', 'x-reader-id'}
MCP_HEADERS = {'authorization', 'mcp-protocol-version', 'mcp-session-id', 'last-event-id'}


def search_chunks(markdown):
    """Keep fallback results aligned with the reader's numbered sections."""
    heading, number, fence, block = '', 0, None, []

    def emit():
        text = '\n'.join(block).strip()
        for offset in range(0, len(text), 1000):
            part = text[offset:offset + 1000]
            if part.strip():
                yield {'section': f'section-{number}', 'heading': heading, 'text': part}

    for line in markdown.splitlines():
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})([^\r\n]*)$', line)
        if marker and marker[1][0] == '`' and '`' in marker[2]:
            marker = None
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        match = re.match(r'^ {0,3}(#{1,6})\s+(.+)', line) if not fence else None
        if match:
            yield from emit()
            block.clear()
            number += 1
            heading = re.sub(r'[*`]', '', match[2]).strip()
        if not line.strip() and block:
            yield from emit()
            block.clear()
        else:
            block.append(line)
    yield from emit()


class LocalLibrary:
    def __init__(self, store, course_files, settings, state):
        self.store = store
        self.settings = settings
        self.courseware = CoursewareSource(course_files, cache_dir=state / 'courseware')
        self.lock = threading.RLock()
        self.notes = {}
        self.files = {}
        self.images = {}
        self.pdfs = {}
        self.pages = {}
        self.version = None
        self.catalog = None
        self.fallback = {}

    def snapshot(self):
        with self.lock:
            rows = [row for row in self.store.iter_list_items()
                    if row.get('status') == 'completed' and row.get('has_note')]
            keys = {}
            for row in rows:
                directory = self.store.paths.get(row['id'])
                if directory is not None:
                    keys[row['id']] = (row.get('updated_at', ''), directory, recording_stamp(directory / 'session.json'))
            version = tuple(sorted(keys.items()))
            if self.version == version:
                return self.catalog
            current = {}
            for ident, key in version:
                if ident in self.notes and self.notes[ident][0] == key:
                    current[ident] = self.notes[ident]
                    continue
                record = self.store.find(ident)
                if record is None:
                    continue
                session = {**record.metadata, 'directory': str(record.directory),
                           'segments': record.segments, **public_chapters(record.metadata)}
                asset_paths = {}
                def read_asset(name):
                    note = session.get('ai_note_summary') or {}
                    path = safe_path(record.directory, f"{note.get('review_package', '')}/assets/{name}")
                    payload = path.read_bytes()
                    asset_paths[hashlib.sha256(payload).hexdigest()] = path
                    return payload

                try:
                    exported = export_note(session, read_asset)
                except (OSError, ValueError):
                    logger.warning('Could not read some figures from local note %s', ident)
                    asset_paths.clear()
                    summary = session.get('ai_note_summary') or {}
                    session['ai_note_summary'] = {**summary, 'summary': NOTE_IMAGE.sub(
                        lambda match: match[1], str(summary.get('summary') or ''))}
                    exported = export_note(session)
                if exported:
                    exported.pop('images')
                    exported.pop('body')
                    # After an edit, the publisher checks unchanged sections against
                    # the source Markdown, before image URLs are rewritten for export.
                    summary = session.get('ai_note_summary') or {}
                    source = {name: summary.get(name) for name in ('summary', 'material_version')}
                    current[ident] = (key, exported, asset_paths, session.get('category') or '', source)
            self.notes = current
            self.files = {item['catalogEntry']['file']: item['note'] for _, item, _, _, _ in current.values()}
            self.images = {digest: path for _, _, assets, _, _ in current.values() for digest, path in assets.items()}
            notes = sorted((item['catalogEntry'] for _, item, _, _, _ in current.values()),
                           key=lambda note: (note['date'], note['id']), reverse=True)
            self.catalog = {'notes': notes, 'courses': sorted({note['course'] for note in notes}),
                            'publishedAt': datetime.now(timezone.utc).isoformat()}
            self.version = version
            self.fallback.clear()
            return self.catalog

    def search_index(self, sources):
        if sources not in self.fallback:
            if sources:
                chunks = [
                    {'note': note['id'], 'kind': 'source', 'section': 'source-' + source['id'],
                     'heading': '课堂原文 S' + source['id'], 'part': 'note', 'cipher': source['cipher']}
                    for note in self.files.values() for source in note['sources']
                ]
            else:
                chunks = [{'note': note['id'], 'kind': 'note', **part}
                          for note in self.files.values() for part in search_chunks(note['markdown'])]
            self.fallback[sources] = chunks
        return self.fallback[sources]

    def resources(self):
        with self.lock:
            self.snapshot()
            library = {}
            for course in sorted(set(self.settings.categories) | {item[3] for item in self.notes.values()}):
                if course:
                    library[course], _ = self.courseware._materials(course)
            pdfs, paths, pages, links, related = {}, {}, {}, {}, {}
            for course_materials in library.values():
                for material, path in course_materials.values():
                    digest = material['sha256']
                    folder = self.courseware.local_pages / digest
                    existing_pages = pages_current(folder, digest)
                    if not existing_pages:
                        folder = PUBLISH_STATE / 'courseware' / 'pages' / digest
                        existing_pages = pages_current(folder, digest)
                    pdfs[material['id']] = {**material, 'pageImages': existing_pages}
                    paths[digest] = path
                    if existing_pages:
                        pages[digest] = folder
            for ident, (_, item, _, course, source) in self.notes.items():
                note = item['note']
                available = library.get(course, {})
                by_sha = {material['sha256']: material for material, _ in available.values()}
                sections, mapping_version = self.courseware._links({'id': ident, 'ai_note_summary': source}, note, by_sha)
                used = (source.get('material_version') or {}).get('course_files') or {}
                materials = {available[asset][0]['id'] for asset in used if asset in available}
                materials.update(target['pdf'] for section in sections for target in section['targets'])
                related[note['id']] = sorted(materials)
                if sections:
                    links[note['id']] = {'version': note['version'], 'mapping_version': mapping_version,
                                         'sections': sections, 'materials': related[note['id']]}
            self.pdfs, self.pages = paths, pages
            return ({'pdfs': list(pdfs.values()), 'noteMaterials': related},
                    {'enabled': bool(self.courseware.enabled()), 'notes': links})

    def questions(self):
        for course in self.settings.categories:
            root = homework_dir(self.settings, course)
            for path in sorted(root.glob('*/question.json')):
                if not QUESTION_ID.fullmatch(path.parent.name):
                    continue
                try:
                    question = read_question(path.parent)
                except (HTTPException, OSError, ValueError):
                    continue
                if question.get('publish'):
                    yield course, question, path.parent

    def homework(self):
        questions = []
        for course, item, _ in self.questions():
            question = {key: item.get(key, '') for key in ('id', 'chapter', 'number', 'statement', 'solution')}
            question['course'] = course
            question['attachments'] = [
                {'path': item['id'] + '/' + asset['file'], 'name': asset['name'], 'type': asset['type']}
                for asset in item.get('attachments', [])
            ]
            questions.append(question)
        return {'schemaVersion': 1, 'questions': questions}

    def attachment(self, question_id, name):
        for _, item, folder in self.questions():
            if item['id'] != question_id:
                continue
            for asset in item.get('attachments', []):
                if asset['file'] == name and asset['type'] in TYPES.values():
                    path = folder / name
                    if path.is_file() and not path.is_symlink():
                        return FileResponse(path, media_type=asset['type'], headers={'X-Content-Type-Options': 'nosniff'})
        raise HTTPException(404)


class LocalReaderProcess:
    def __init__(self, site, state):
        self.entry = site / 'hosting/server.js'
        self.state = state
        self.process = None
        self.runtime = None
        self.lock = asyncio.Lock()

    async def socket(self):
        async with self.lock:
            if self.process and self.process.returncode is None:
                return self.socket_path
            await self._close()
            if sys.platform == 'win32':
                raise HTTPException(503, '本地 Sharing Notes 阅读器暂不支持 Windows')
            node = shutil.which('node') or next((candidate for candidate in (
                '/opt/homebrew/bin/node', '/usr/local/bin/node',
            ) if os.access(candidate, os.X_OK)), None)
            if node is None:
                raise HTTPException(503, '本地 Sharing Notes 需要 Node.js 22.13 或更新版本')
            self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.runtime = tempfile.TemporaryDirectory(prefix='sonalore-notes-', dir='/tmp')
            self.socket_path = str(Path(self.runtime.name) / 'reader.sock')
            env = {name: os.environ[name] for name in ('PATH', 'NODE_EXTRA_CA_CERTS', 'SSL_CERT_FILE') if name in os.environ}
            try:
                self.process = await asyncio.create_subprocess_exec(
                    node, str(self.entry), str(self.state), self.socket_path,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, env=env,
                )
                ready = await asyncio.wait_for(self.process.stdout.readline(), 10)
                if ready != b'ready\n':
                    raise OSError('Sharing Notes did not start')
            except (OSError, TimeoutError):
                await self._close()
                raise HTTPException(503, '本地 Sharing Notes 无法启动，请检查 Node.js 版本') from None
            return self.socket_path

    async def _close(self):
        if self.process:
            if self.process.returncode is None:
                self.process.stdin.close()
                try:
                    await asyncio.wait_for(self.process.wait(), 2)
                except TimeoutError:
                    self.process.kill()
                    await self.process.wait()
            self.process = None
        if self.runtime:
            self.runtime.cleanup()
            self.runtime = None

    async def close(self):
        async with self.lock:
            await self._close()

    async def proxy(self, request):
        origin = str(request.base_url).rstrip('/')
        path = request.url.path.removeprefix(PREFIX)
        mcp = path == '/mcp'
        provided_origin = request.headers.get('origin')
        if (provided_origin is not None and provided_origin != origin
                or not mcp and request.method not in {'GET', 'HEAD'} and provided_origin != origin):
            raise HTTPException(403)
        server = request.scope.get('server')
        if not server or not isinstance(server[1], int):
            raise HTTPException(503)
        accepted = FORWARD | MCP_HEADERS if mcp else FORWARD
        headers = {key: value for key, value in request.headers.items() if key in accepted}
        headers.update({'x-reader-origin': origin, 'x-reader-port': str(server[1])})
        has_body = request.method not in {'GET', 'HEAD'}
        socket = await self.socket()
        client = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=socket), timeout=httpx.Timeout(600, connect=5))
        outgoing = client.build_request(
            request.method, 'http://localhost' + path, params=list(request.query_params.multi_items()),
            headers=headers, content=request.stream() if has_body else None,
        )
        try:
            result = await client.send(outgoing, stream=True)
        except httpx.RequestError:
            await client.aclose()
            raise HTTPException(503, '本地 Sharing Notes 请求失败，可以重试') from None

        async def close():
            await result.aclose()
            await client.aclose()

        headers = {key: value for key, value in result.headers.items()
                   if key in {'cache-control', 'content-type', 'content-security-policy', 'referrer-policy',
                              'x-accel-buffering', 'x-content-type-options', 'x-robots-tag', 'allow',
                              'www-authenticate', 'mcp-session-id', 'mcp-protocol-version'}}
        return StreamingResponse(result.aiter_raw(), status_code=result.status_code,
                                 headers=headers, background=BackgroundTask(close))


def local_reader_router(store, site, state, course_files, settings):
    def local_request(request: Request):
        try:
            local_peer = request.client and ip_address(request.client.host).is_loopback
        except ValueError:
            local_peer = False
        if request.url.hostname not in LOCAL_HOSTS or not local_peer or request.headers.get('sec-fetch-site') == 'cross-site':
            raise HTTPException(403)

    router = APIRouter(prefix=PREFIX, include_in_schema=False, dependencies=[Depends(local_request)])
    library = LocalLibrary(store, course_files, settings, state)
    sidecar = LocalReaderProcess(site, state)
    router.add_event_handler('shutdown', sidecar.close)

    @router.get('/data/{path:path}')
    def data(path: str, request: Request):
        with library.lock:
            index = library.snapshot()
            if path == 'catalog.json':
                return conditional(index, request)
            if path in {'search-notes.json', 'search-sources.json'}:
                return conditional(library.search_index(path == 'search-sources.json'), request)
            if path in {'resources.json', 'page-links.json'}:
                resources, links = library.resources()
                return conditional(resources if path == 'resources.json' else links, request)
            if NOTE_PATH.fullmatch(path) and path in library.files:
                return conditional(library.files[path], request)
            if match := PNG_PATH.fullmatch(path):
                image = library.images.get(match[1])
                if image and image.is_file():
                    return FileResponse(image, media_type='image/png',
                                        headers={'Cache-Control': 'private, max-age=31536000, immutable'})
            if match := PAGE_PATH.fullmatch(path):
                if match[1] not in library.pages:
                    library.resources()
                folder = library.pages.get(match[1])
                if folder and (folder / match[2]).is_file():
                    return FileResponse(folder / match[2])
        raise HTTPException(404)

    @router.api_route('/media/{name}', methods=['GET', 'HEAD'])
    def media(name: str, request: Request):
        match = PDF_PATH.fullmatch(name)
        if not match:
            raise HTTPException(404)
        with library.lock:
            if match[1] not in library.pdfs:
                library.resources()
            path = library.pdfs.get(match[1])
        if not path or not path.is_file():
            raise HTTPException(404)
        download = request.query_params.get('download') == '1'
        return FileResponse(path, media_type='application/pdf', filename=path.name if download else None)

    @router.get('/homework-bank/catalog.json')
    def homework(request: Request):
        return conditional(library.homework(), request)

    @router.get('/homework-bank/{question_id}/{name}')
    def attachment(question_id: str, name: str):
        if not QUESTION_ID.fullmatch(question_id) or not re.fullmatch(r'[a-f0-9]{32}\.(png|jpg|webp|pdf)', name):
            raise HTTPException(404)
        return library.attachment(question_id, name)

    @router.api_route('/api/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'DELETE'])
    @router.get('/ai-share/{path}')
    @router.api_route('/mcp', methods=['GET', 'POST', 'DELETE'])
    async def proxy(request: Request, path: str = ''):
        return await sidecar.proxy(request)

    @router.get('/ai')
    @router.get('/ai/')
    def ai(request: Request):
        query = [(key, value) for key, value in request.query_params.multi_items() if key != 'ai']
        query.append(('ai', '1'))
        return RedirectResponse(PREFIX + '/?' + urlencode(query))

    @router.api_route('/{path:path}', methods=['GET', 'HEAD'])
    def static(path: str):
        file = {'': 'index.html', 'study-report': 'study-report.html', 'connections': 'connections.html'}.get(path, path)
        try:
            target = safe_path(site / 'docs', file)
        except ValueError:
            raise HTTPException(404) from None
        if not target.is_file() or target.suffix not in {'.html', '.css', '.js', '.png', '.svg', '.woff', '.woff2', '.ttf', '.mjs', '.wasm', '.map', '.bcmap', '.icc', '.pfb'}:
            raise HTTPException(404)
        return FileResponse(target, headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff',
                                            'X-Robots-Tag': 'noindex, nofollow'})

    return router, sidecar
