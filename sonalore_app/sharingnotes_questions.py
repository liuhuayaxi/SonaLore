"""Keep the homework and exam papers online equal to the library, byte for byte.

A catalog replaces the one online as a whole, and only the one that was compared with. Questions
that are online but unknown to the library are never taken down: then something is wrong here.
"""
from __future__ import annotations

import hashlib
import json

from .homework import BANKS, file_sha, published, withdrawn
from .sharingnotes_publish import BANKS_PATH, PublishError, _now, _process_lock


def _ask(transport, method, path, body=b'', content_type='application/json'):
    status, answer = transport.request(method, BANKS_PATH + '/' + path, body, content_type)
    if status in (401, 403):
        raise PublishError(f'发布令牌无效或无权限（HTTP {status}）')
    if status >= 500 or not isinstance(answer, dict):
        raise PublishError(f'发布接口返回 HTTP {status}')
    return status, answer


def publish_bank(publisher, settings, bank):
    text, files = published(settings, bank)
    rows, sha = json.loads(text)['questions'], hashlib.sha256(text).hexdigest()
    transport = publisher.transport
    status, there = _ask(transport, 'GET', bank)
    if status != 200:  # a release from before the banks says 400
        return {'status': 'unsupported', 'error': f'这个网站还不能接收题库（HTTP {status}），要先更新网站'}
    here = {address: file_sha(path) for address, path in files.items()}
    originals = [address for address in files if address.startswith('originals/')]
    missing = [address for address in files if address not in originals and there['files'].get(address) != here[address]]
    if not rows and not there['sha256']:
        return {'status': 'unchanged', 'questions': 0, 'sha256': None}
    if there['sha256'] != sha:
        online = _ask(transport, 'GET', bank + '/catalog')[1].get('questions', []) if there['sha256'] else []
        lost = {row['id'] for row in online} - {row['id'] for row in rows} - withdrawn(settings)
        if lost:
            names = [f"{row['chapter']} {row['number']}" for row in online if row['id'] in lost]
            return {'status': 'held', 'error': f'线上有 {len(lost)} 题在本机资料库里找不到，没有改动线上：' + '、'.join(names[:5]) + (' 等' if len(names) > 5 else '')}
    blobs = {here[address]: ('pdf', 'application/pdf', files[address]) for address in originals}
    publisher._ensure_blobs(blobs, blobs)

    def upload(address):
        for attempt in range(3):  # a connection that breaks costs this file, not the whole bank
            try:
                code, answer = _ask(transport, 'PUT', f'{bank}/files/{address}', files[address].read_bytes(), 'application/octet-stream')
                break
            except PublishError:
                if attempt == 2:
                    raise
        if code != 200 or answer.get('sha256') != here[address]:
            raise PublishError(answer.get('error') or f'上传 {address} 后校验值不一致')
    publisher._run_blob_batch(missing, upload)
    if there['sha256'] == sha:
        return {'status': 'accepted' if missing else 'unchanged', 'questions': len(rows), 'sha256': sha, 'files': len(missing)}
    code, answer = _ask(transport, 'PUT', f"{bank}?replaces={there['sha256'] or 'none'}", text)
    if code == 200 and answer.get('sha256') == sha:
        return {'status': 'accepted', 'questions': len(rows), 'sha256': sha, 'files': len(missing)}
    if answer.get('status') == 'conflict':
        raise PublishError('线上的题库刚被别处更新，重新比对后再发布')
    if answer.get('status') == 'missing_files':
        raise PublishError('线上缺少文件：' + '、'.join(answer['missing'][:3]))
    return {'status': 'rejected', 'error': str(answer.get('error') or f'HTTP {code}')[:400]}


def publish_questions(publisher, settings):
    """Both banks; one that fails does not hold up the other."""
    results = []
    with _process_lock(publisher.state.path):
        publisher.state.reload()
        for bank in BANKS:
            try:
                result = publish_bank(publisher, settings, bank)
            except PublishError as exc:
                result = {'status': 'retry', 'error': str(exc)[:400]}
            except Exception as exc:  # noqa: BLE001 - a missing figure must not stop the notes
                result = {'status': 'error', 'error': f'{type(exc).__name__}: {getattr(exc, "detail", None) or exc}'[:400]}
            results.append({'bank': bank, **result, 'at': _now()})
        publisher.state.save()  # the originals that the server has confirmed
    return results
