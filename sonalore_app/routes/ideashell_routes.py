"""IdeaShell OAuth connection, preview, push, verify, reconcile, and pull routes."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import html
import json
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import HTMLResponse

from sonalore_app.ideashell_attachments import (
    audio_attachment_arguments_many,
    audio_file_metadata,
    document_attachment_arguments,
    image_attachment_batches,
)
from sonalore_app.ideashell_auto_push import PermanentPushError
from sonalore_app.ideashell_note_assets import prepare_push_assets, restore_image_markdown
from sonalore_app.note_content import compose_push, compose_push_part, summary_from_archive, transcript_blocks
from sonalore_app.storage import RecordingRecord, local_now, safe_component

IDEASHELL_APPEND_BATCH_BYTES = 1_500_000
IDEASHELL_TRASH_FOLDER = '待删除'
_IDEASHELL_DATE_PREFIX = re.compile(r"^\d{4}\s+")


def nested_string(payload: Any, keys: set[str]) -> str:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in keys and isinstance(value, str) and value.strip():
                return value.strip()
        for value in payload.values():
            found = nested_string(value, keys)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = nested_string(value, keys)
            if found:
                return found
    return ""


def ideashell_note_id(payload: dict[str, Any]) -> str:
    value = nested_string(payload, {"note_id", "noteId", "id"})
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        text_value = str(payload.get("text") or "")
        match = re.search(r"(?:note_id|noteId):\s*([a-f0-9]{32})", text_value, re.I)
        value = match.group(1) if match else ""
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        raise RuntimeError("IdeaShell 返回结果中没有有效的 note_id")
    return value


def ideashell_folder_id(payload: dict[str, Any]) -> str:
    value = nested_string(payload, {"folder_id", "folderId", "id"})
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        text_value = str(payload.get("text") or "")
        match = re.search(r"folder_id:\s*([a-f0-9]{32})", text_value, re.I)
        value = match.group(1) if match else ""
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        raise RuntimeError("IdeaShell 返回结果中没有有效的 folder_id")
    return value


def ideashell_note_content(payload: dict[str, Any]) -> str:
    value = nested_string(payload, {"content", "body", "markdown", "text"})
    if not value:
        raise RuntimeError("IdeaShell 笔记没有可拉取的 Markdown 正文")
    primary = re.search(r"^\*\*Memo \d+:[^\n]*\*\*[ \t]*\n(?:summary:[^\n]*\n)?", value, re.M)
    if primary and re.search(r'^## Memos\s*$', value, re.M):
        value = value[primary.end():]
        boundary = re.search(r"^(?:\*\*Memo \d+:[^\n]*\*\*|## (?:Audios|Links|Images|Documents))\s*$", value, re.M)
        if boundary:
            value = value[:boundary.start()]
        value = value.strip()
        if not value:
            raise RuntimeError("IdeaShell 笔记主正文为空，本地笔记未被覆盖")
    return value


def ideashell_error_text(exc: BaseException) -> str:
    if isinstance(exc, BaseExceptionGroup):
        children = [ideashell_error_text(item) for item in exc.exceptions]
        children = [item for item in children if item]
        return "; ".join(dict.fromkeys(children)) or str(exc)
    return str(exc).strip() or exc.__class__.__name__


def ideashell_note_title(record: RecordingRecord, max_length: int = 30) -> str:
    metadata = record.metadata
    times = [
        (metadata.get("course_time") or {}).get("start")
        if isinstance(metadata.get("course_time"), dict)
        else None,
        metadata.get("recorded_at"),
        metadata.get("started_at"),
    ]
    date_prefix = ""
    for value in times:
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            stamp = datetime.fromisoformat(value.strip().replace("/", "-"))
        except ValueError:
            continue
        date_prefix = stamp.strftime("%m%d")
        break
    base = _IDEASHELL_DATE_PREFIX.sub("", str(metadata.get("title") or "未命名录音").strip()).strip()
    title = f"{date_prefix} {base}" if date_prefix else base
    limit = max(1, int(max_length or 30))
    return title[:limit].strip() or "课堂"


def ideashell_audio_preview(metadata: dict[str, Any]) -> dict[str, Any]:
    keys = ("name", "bytes", "sha256", "compressed", "source_bytes", "bit_rate")
    return {key: metadata[key] for key in keys if key in metadata}


def ideashell_folders(payload: Any) -> list[dict[str, str]]:
    folders: list[dict[str, str]] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            folder_id = nested_string(value, {"folder_id", "folderId", "id"})
            name = nested_string(value, {"name", "title", "folder_name", "folderName"})
            if re.fullmatch(r"[a-f0-9]{32}", folder_id) and name:
                item = {"id": folder_id, "name": name}
                if item not in folders:
                    folders.append(item)
            for child in value.values():
                visit(child)
            text_value = value.get("text")
            if isinstance(text_value, str):
                for match in re.finditer(r"-\s*(.+?)\s*\[folder_id:\s*([a-f0-9]{32})\]", text_value, re.I):
                    folders.append({"id": match.group(2), "name": match.group(1).strip()})
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(payload)
    return folders


def _ideashell_trim(value, depth=0):
    if isinstance(value, dict):
        return {k: _ideashell_trim(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_ideashell_trim(v, depth + 1) for v in value[:40]]
    if isinstance(value, str) and len(value) > 300:
        return value[:300] + f'…(+{len(value) - 300})'
    return value


def register_ideashell_routes(host) -> APIRouter:
    router = APIRouter()

    async def ideashell_recording_audio_parts(record: RecordingRecord) -> list[dict[str, Any]]:
        if record.metadata.get('material_only_note') and not record.segments:
            raise ValueError('本次按课件整理，录音附件已略过')
        from sonalore_app.media_retention import file_worker

        try:
            source = Path(await file_worker(record.ensure_aac))
        except (FileNotFoundError, OSError) as exc:
            raise ValueError(f"这条录音没有可用的音频文件：{exc}") from exc
        title = safe_component(str(record.metadata.get("title") or "课堂录音"), "课堂录音")

        def prepare():
            try:
                item = audio_file_metadata(source, filename=f"{title}.aac")
                return [{**item, "part_index": 1, "part_count": 1}]
            except ValueError as exc:
                if "超过闪念贝壳单个录音附件" not in str(exc):
                    raise
            source_bytes = source.stat().st_size
            with tempfile.TemporaryDirectory(prefix="sonalore-ideashell-audio-") as raw:
                destinations = [Path(raw) / f"part-{index}.aac" for index in (1, 2)]

                def read_parts(**encoding):
                    return [
                        {
                            **audio_file_metadata(path, filename=f"{title}（第{index}段）.aac"),
                            "source_bytes": source_bytes,
                            "part_index": index,
                            "part_count": 2,
                            **encoding,
                        }
                        for index, path in enumerate(destinations, 1)
                    ]

                try:
                    host.split_audio_to_aac_lossless(source, destinations)
                    return read_parts(compressed=False, encoding="copy")
                except (ValueError, OSError):
                    pass
                last_error = None
                for bitrate in (32_000, 24_000, 16_000, 12_000):
                    try:
                        host.split_audio_to_aac(source, destinations, bit_rate=bitrate)
                        return read_parts(compressed=True, bit_rate=bitrate, encoding="aac_reencode")
                    except (ValueError, OSError) as exc:
                        last_error = exc
                raise ValueError(f"录音拆分后仍无法满足闪念贝壳附件限制：{last_error}")

        return await file_worker(prepare)

    async def ensure_ideashell_course_folder(connection: Any, category: str) -> str:
        listing = await connection.call_tool("folder_list", {})
        normalized = str(category or "未分类").strip() or "未分类"

        def folder_name(value: str) -> str:
            value = re.sub(r"^\s*[^\w\u4e00-\u9fff]+\s*", "", value, flags=re.UNICODE)
            return re.split(r"\s+#", value, maxsplit=1)[0].strip()

        for folder in ideashell_folders(listing):
            candidate = folder_name(folder["name"])
            if candidate == normalized or candidate.startswith(f"{normalized} "):
                return folder["id"]
        created = await connection.call_tool("folder_create", {"name": normalized})
        return ideashell_folder_id(created)

    @router.post("/api/ideashell/connect")
    async def ideashell_connect(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            connection = host.ideashell_manager.connection(str(payload.get("server_url") or ""))
            return await connection.start_connect(str(payload.get("callback_url") or ""))
        except (ValueError, ImportError, ModuleNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/ideashell/status")
    async def ideashell_status(request: Request, server_url: str) -> dict[str, Any]:
        try:
            connection = host.ideashell_manager.connection(server_url)
            status = connection.status()
            if status["status"] == "saved":
                return await connection.start_connect(
                    str(request.base_url).rstrip("/") + "/api/ideashell/oauth/callback",
                    wait_seconds=0,
                )
            return status
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/ideashell/oauth/callback", response_class=HTMLResponse)
    async def ideashell_oauth_callback(
        code: str = "", state: str | None = None, iss: str | None = None, error: str = ""
    ) -> HTMLResponse:
        def result(title: str, detail: str, *, status: int = 400) -> HTMLResponse:
            close_window = "<script>setTimeout(() => window.close(), 1200)</script>" if status == 200 else ""
            return HTMLResponse(
                '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                f"<title>{html.escape(title)} · SonaLore</title>"
                '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">'
                '<script src="/static/js/theme.js?v=sonalore-rename-1"></script>'
                '<link rel="stylesheet" href="/static/ui.css?v=20261119-paper">'
                '<link rel="stylesheet" href="/static/appearance.css?v=20261119-paper">'
                '<link rel="stylesheet" href="/static/status.css?v=20261119-paper">'
                '</head><body class="status-window"><main class="status-page"><section class="launch-card">'
                f"<h1>{html.escape(title)}</h1><p>{html.escape(detail)}</p>"
                f"</section></main>{close_window}</body></html>",
                status_code=status,
            )

        if error:
            return result("IdeaShell 授权未完成", error)
        if not code:
            return result("IdeaShell 授权未完成", "授权回调缺少 code，请返回 SonaLore 重新发起授权。")
        try:
            await host.ideashell_manager.deliver_callback(code, state, iss)
        except ValueError as exc:
            return result("IdeaShell 授权未完成", str(exc))
        return result("IdeaShell 授权已提交", "你可以关闭此窗口并返回 SonaLore。", status=200)

    @router.post("/api/recordings/{session_id}/ideashell/preview")
    async def preview_ideashell_push(session_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        try:
            mode = str(payload.get("content_mode") or "combined")
            try:
                audio_parts = (
                    await host.ideashell_recording_audio_parts(record)
                    if payload.get("include_audio") is not False
                    else []
                )
                audio_error = ""
            except (ValueError, OSError) as exc:
                audio_parts = []
                audio_error = str(exc)
            archive, images, documents, bindings = await asyncio.to_thread(
                prepare_push_assets, record, compose_push(record, mode)
            )
            archive.update(
                note_count=1,
                split=len(audio_parts) > 1,
                audio_parts=[ideashell_audio_preview(audio) for audio in audio_parts],
            )
            if audio_parts:
                archive["audio"] = ideashell_audio_preview(audio_parts[0])
            if audio_error:
                archive["audio_error"] = audio_error
            archive["title"] = ideashell_note_title(record)
            archive['sync'] = record.metadata.get('ideashell_sync') or {}
            return archive
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def auto_push_generated_note(session_id: str, generation_id: str = '') -> dict[str, Any]:
        from sonalore_app.ideashell_sync import FileTokenStorage, IDEASHELL_SERVERS

        record = host.recording_store.find(session_id)
        if record is None:
            raise ValueError('没有找到这条录音')
        sync = record.metadata.get('ideashell_sync') or {}
        if generation_id and sync.get('auto_generation_id') == generation_id and sync.get('status') == 'synced':
            return {'synced': True}
        server = (record.metadata.get('ideashell_sync') or {}).get('server_url') or host.ideashell_manager.active_url
        if not server:
            saved = [url for url in IDEASHELL_SERVERS.values() if FileTokenStorage(url).has_saved_tokens()]
            if len(saved) != 1:
                raise ValueError('请先在设置中连接闪念贝壳；自动推送需要已授权的区域')
            server = saved[0]
        mode = (
            sync.get('content_mode')
            if sync.get('content_mode') in {'combined', 'summary', 'transcript'}
            else ('combined' if transcript_blocks(record) else 'summary')
        )
        keep_audio = bool(sync.get('note_id') and sync.get('audio_sha256'))
        payload = {
            'content_mode': mode,
            'include_audio': keep_audio,
            'server_url': server,
            '_auto_generation_id': generation_id,
        }
        if keep_audio:
            payload['reuse_confirmed_audio'] = True
        try:
            preview = await host.preview_ideashell_push(session_id, payload)
        except HTTPException as exc:
            if exc.status_code == 400 and not isinstance(exc.__cause__, OSError):
                raise PermanentPushError(exc.detail) from exc
            raise
        audio = [item['sha256'] for item in preview.get('audio_parts') or []]
        if keep_audio and not audio:
            raise RuntimeError(
                '上次推送带有录音，但录音附件暂时无法准备：'
                + str(preview.get('audio_error') or '未知原因')
                + '；可在推送预览中手动推送'
            )
        return await host.push_recording_summary_to_ideashell(
            session_id,
            {
                **payload,
                'preview_digest': preview['digest'],
                'assets_digest': preview['assets_digest'],
                'audio_sha256s': audio,
            },
        )

    @router.post("/api/recordings/{session_id}/ideashell/push")
    @host.recording_operation
    async def push_recording_summary_to_ideashell(
        session_id: str, payload: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        summary = record.metadata.get("ai_note_summary")
        try:
            mode = str(payload.get("content_mode") or "combined")
            try:
                audio_parts = (
                    await host.ideashell_recording_audio_parts(record)
                    if payload.get("include_audio") is not False
                    else []
                )
                audio_error = ""
            except (ValueError, OSError) as exc:
                audio_parts = []
                audio_error = str(exc)
            archive, images, documents, bindings = await asyncio.to_thread(
                prepare_push_assets, record, compose_push(record, mode)
            )
            if (images or documents) and payload.get('assets_digest') != archive['assets_digest']:
                raise ValueError('图片附件已更新，请重新预览后推送')
            legacy_preview = payload.get("split_parts") or []
            if len(audio_parts) == 2 and legacy_preview:
                midpoint = max(1.0, float(record.duration) / 2.0)
                archives = [
                    compose_push_part(record, mode, 0, midpoint, 1),
                    compose_push_part(record, mode, midpoint, float(record.duration), 2),
                ]
                preview_parts = legacy_preview
                if len(preview_parts) != 2 or any(
                    str(preview_parts[index].get("digest") or "") != archives[index]["digest"]
                    or str(preview_parts[index].get("audio_sha256") or "") != audio_parts[index]["sha256"]
                    for index in range(2)
                ):
                    raise ValueError("内容或录音已更新，请重新预览后推送")
            else:
                if payload.get("preview_digest") and payload["preview_digest"] != archive["digest"]:
                    raise ValueError("内容已更新，请重新预览后推送")
                preview_hashes = payload.get("audio_sha256s")
                if preview_hashes is not None and preview_hashes != [audio["sha256"] for audio in audio_parts]:
                    raise ValueError("录音文件已更新，请重新预览后推送")
                if len(audio_parts) > 1 and preview_hashes is None:
                    raise ValueError("请先预览两个录音附件后再推送")
                preview_audio_sha256 = str(payload.get("audio_sha256") or "").strip()
                if preview_audio_sha256 and audio_parts and preview_audio_sha256 != audio_parts[0]["sha256"]:
                    raise ValueError("录音文件已更新，请重新预览后推送")
            sync = record.metadata.get("ideashell_sync")
            sync = dict(sync) if isinstance(sync, dict) else {}
            previous_ids = [str(value) for value in (sync.get("note_ids") or []) if value]
            if not previous_ids and sync.get("note_id"):
                previous_ids = [str(sync["note_id"])]
            create_new = payload.get("create_new") is True
            operation = sync.get('create_operation') or {}
            if operation.get('status') in {'sending', 'unknown'} and not create_new:
                operation['status'] = 'unknown'
                sync.update(status='unknown', create_operation=operation)
                record.metadata['ideashell_sync'] = sync
                record.save_metadata()
                raise HTTPException(
                    409,
                    '上次新建结果未知，普通重试不会再次新建。请在 IdeaShell 查找后填写笔记 ID 核对关联；确认需要另一篇时，单独选择“明确新建另一篇”。',
                )
            replaced = (
                list(previous_ids)
                if (
                    previous_ids
                    and not create_new
                    and sync.get("status") in {"synced", "local_changes"}
                    and payload.get("replace_existing") is not False
                )
                else []
            )
            create_new = create_new or bool(replaced)
            server_url = sync.get("server_url") if previous_ids else payload.get("server_url")
            connection = host.ideashell_manager.connection(str(server_url or payload.get("server_url") or ""))
            folder_id = await host.ensure_ideashell_course_folder(
                connection, str(record.metadata.get("category") or "未分类")
            )
            schemas = await connection.list_tools()
            note_ids: list[str] = []
            note_id = previous_ids[0] if previous_ids and not create_new else ""
            if note_id and "folder_notes" in schemas:
                visible = await connection.call_tool("folder_notes", {"folder_id": folder_id})
                if note_id not in json.dumps(visible, ensure_ascii=False):
                    raise ValueError("已关联的笔记不在课程文件夹中，可能已删除或移走。请在推送预览中选择“新建一篇笔记”后重试")
            excerpt = str(summary.get("abstract") or "").strip() if isinstance(summary, dict) else ""
            excerpt = excerpt[:100] or record._compact_summary(archive["content"], 180)
            schema = schemas.get("note_update" if note_id else "note_create", {})
            image_batches = image_attachment_batches(schema, images, IDEASHELL_APPEND_BATCH_BYTES)
            first_image_count = len(image_batches[0]['images']) if image_batches else 0
            remaining_batches = image_attachment_batches(
                schemas.get('note_update', {}), images[first_image_count:], IDEASHELL_APPEND_BATCH_BYTES
            )
            if remaining_batches and set(schemas.get('note_update', {}).get('required') or []) - {'note_id', 'images'}:
                raise ValueError('当前闪念贝壳接口不支持仅追加图片附件，请重新连接后重试')
            max_title = schema.get("properties", {}).get("title", {}).get("maxLength", 30)
            title = ideashell_note_title(record, int(max_title or 30))
            arguments = {"title": title, "content": archive["content"], "summary": excerpt}
            from sonalore_app.ideashell_sync import same_server

            previous_audio = sync.get('audio_sha256') or []
            if isinstance(previous_audio, str):
                previous_audio = [previous_audio]
            reuse_audio = (
                payload.get('reuse_confirmed_audio') is True
                and bool(audio_parts)
                and bool(note_id)
                and not create_new
                and sync.get('note_id') == note_id
                and bool(sync.get('last_pushed_at'))
                and same_server(str(sync.get('server_url') or ''), connection.server_url)
                and previous_audio == [item['sha256'] for item in audio_parts]
            )
            if audio_parts and not reuse_audio:
                arguments.update(audio_attachment_arguments_many(schema, audio_parts))
            if image_batches:
                arguments.update(image_batches[0])
            if documents:
                arguments.update(document_attachment_arguments(schema, documents))
            resume = bool(
                note_id
                and sync.get('status') == 'partial'
                and operation.get('status') == 'confirmed'
                and operation.get('note_id') == note_id
                and operation.get('content_digest') == archive['digest']
                and sync.get('assets_digest') == archive['assets_digest']
                and 0 < int(sync.get('images_uploaded') or 0) < len(images)
            )
            created_note = False
            if resume:
                first_image_count = int(sync['images_uploaded'])
                remaining_batches = image_attachment_batches(
                    schemas.get('note_update', {}), images[first_image_count:], IDEASHELL_APPEND_BATCH_BYTES
                )
                replaced = [value for value in (sync.get('legacy_note_ids') or []) if value != note_id]
            elif note_id:
                arguments["note_id"] = note_id
                await connection.call_tool("note_update", arguments)
            else:
                created_note = True
                arguments.update({"tag": "SonaLore", "folder_id": folder_id})
                if operation:
                    sync.setdefault('create_history', []).append(dict(operation))
                operation = {
                    'version': 1,
                    'id': uuid.uuid4().hex,
                    'status': 'sending',
                    'server_url': connection.server_url,
                    'folder_id': folder_id,
                    'content_digest': archive['digest'],
                    'reconcile_digest': hashlib.sha256(archive['content'].strip().encode()).hexdigest(),
                    'audio_sha256s': [audio['sha256'] for audio in audio_parts],
                    'assets_digest': archive['assets_digest'],
                    'images_total': len(images),
                    'image_bindings': bindings,
                    'content_mode': mode,
                    'title': title,
                    'started_at': local_now(),
                }
                sync.update(status='sending', create_operation=operation)
                record.metadata['ideashell_sync'] = sync
                record.save_metadata()
                try:
                    result = await connection.call_tool("note_create", arguments)
                    note_id = ideashell_note_id(result)
                    if not note_id:
                        raise RuntimeError('IdeaShell 未返回笔记编号')
                except BaseException:
                    operation.update(status='unknown', updated_at=local_now())
                    sync['status'] = 'unknown'
                    record.save_metadata()
                    raise
                operation.update(status='confirmed', note_id=note_id, updated_at=local_now())
            note_ids.append(note_id)
            old_ids = list(
                dict.fromkeys([*(sync.get("legacy_note_ids") or []), *(previous_ids if create_new else previous_ids[1:])])
            )
            sync.update(
                {
                    "note_ids": note_ids,
                    "note_id": note_ids[0],
                    "status": "partial",
                    "server_url": connection.server_url,
                    "legacy_note_ids": old_ids,
                }
            )
            sync.update(
                image_bindings=bindings,
                assets_digest=archive['assets_digest'],
                images_uploaded=first_image_count,
                images_total=len(images),
            )
            record.metadata["ideashell_sync"] = sync
            record.save_metadata()
            for batch in remaining_batches:
                for attempt in range(3):
                    try:
                        await connection.call_tool('note_update', {'note_id': note_id, **batch})
                        break
                    except Exception:
                        if attempt == 2:
                            raise
                        await host.asyncio.sleep(3 * (attempt + 1))
                sync['images_uploaded'] += len(batch['images'])
                record.save_metadata()
            await connection.call_tool("note_move", {"note_ids": [note_id], "folder_id": folder_id})
            replaced = [
                value
                for value in dict.fromkeys([*replaced, *(sync.pop("retire_pending", None) or [])])
                if value != note_id
            ]
            retired, pending = [], []
            visible_old = ""
            old_folders = [
                value
                for value in dict.fromkeys(
                    [folder_id, str(sync.get("folder_id") or ""), *(sync.pop("retire_folder_ids", None) or [])]
                )
                if value
            ]
            try:
                if replaced and "folder_notes" in schemas:
                    visible_old = json.dumps(
                        [await connection.call_tool("folder_notes", {"folder_id": value}) for value in old_folders],
                        ensure_ascii=False,
                    )
            except Exception as exc:
                sync["retire_error"] = ideashell_error_text(exc)
                pending, replaced = replaced, []
                print(f"IdeaShell 旧版笔记暂未移入待删除 recording={session_id}: {sync['retire_error']}", flush=True)
            for old_id in replaced:
                if old_id not in visible_old:
                    continue
                try:
                    trash = await host.ensure_ideashell_course_folder(connection, IDEASHELL_TRASH_FOLDER)
                    await connection.call_tool("note_move", {"note_ids": [old_id], "folder_id": trash})
                    retired.append(old_id)
                except Exception as exc:
                    sync["retire_error"] = ideashell_error_text(exc)
                    pending.append(old_id)
            if pending:
                sync["retire_pending"] = pending
                sync["retire_folder_ids"] = old_folders
            else:
                sync.pop("retire_error", None)
            sync.update(
                {
                    "note_id": note_ids[0],
                    "note_ids": note_ids,
                    "server_url": connection.server_url,
                    "last_pushed_at": local_now(),
                    "status": "synced",
                    "folder_id": folder_id,
                    "folder_name": str(record.metadata.get("category") or "未分类"),
                    "content_mode": mode,
                    "content_digest": archive["digest"],
                    "image_sha256s": [item['sha256'] for item in images],
                    "document_sha256s": [item['sha256'] for item in documents],
                    "audio_pushed_at": local_now(),
                    "split_parts": max(1, len(audio_parts)),
                }
            )
            if audio_parts:
                sync.update(
                    {
                        "audio_filename": [item["name"] for item in audio_parts]
                        if len(audio_parts) > 1
                        else audio_parts[0]["name"],
                        "audio_sha256": [item["sha256"] for item in audio_parts]
                        if len(audio_parts) > 1
                        else audio_parts[0]["sha256"],
                        "audio_bytes": [item["bytes"] for item in audio_parts]
                        if len(audio_parts) > 1
                        else audio_parts[0]["bytes"],
                    }
                )
            elif created_note:
                for key in ("audio_filename", "audio_sha256", "audio_bytes"):
                    sync.pop(key, None)
            if audio_error:
                sync["audio_error"] = audio_error
            else:
                sync.pop("audio_error", None)
            if payload.get('_auto_generation_id'):
                sync['auto_generation_id'] = payload['_auto_generation_id']
            host.ideashell_auto_push.cancel_edits(record)
            record.metadata["ideashell_sync"] = sync
            record.save_metadata()
            return {
                "synced": True,
                "direction": "push",
                "note_id": note_ids[0],
                "note_ids": note_ids,
                "parts": max(1, len(audio_parts)),
                "note_count": 1,
                "audio_attached": bool(audio_parts),
                "audio_reused": reuse_audio,
                "audio": [ideashell_audio_preview(item) for item in audio_parts]
                if len(audio_parts) > 1
                else (ideashell_audio_preview(audio_parts[0]) if audio_parts else None),
                "audio_error": audio_error,
                "images_attached": len(images),
                "documents_attached": len(documents),
                "retired_note_ids": retired,
                "session": record.public(include_segments=False),
            }
        except HTTPException:
            raise
        except (ValueError, RuntimeError, ImportError, ModuleNotFoundError, OSError) as exc:
            print(f"IdeaShell 推送失败 recording={session_id}: {exc}", flush=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            detail = ideashell_error_text(exc)
            print(f"IdeaShell 推送异常 recording={session_id}: {detail}", flush=True)
            raise HTTPException(status_code=502, detail=f"IdeaShell 推送失败：{detail}") from exc

    @router.post('/api/recordings/{session_id}/ideashell/verify')
    @host.recording_operation
    async def verify_ideashell_note(session_id: str, payload: dict[str, Any] = Body(default={})):
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(404, '没有找到这条录音')
        sync = dict(record.metadata.get('ideashell_sync') or {})
        note_id = str(sync.get('note_id') or '')
        if not note_id:
            raise HTTPException(400, '尚未推送')
        connection = host.ideashell_manager.connection(str(sync.get('server_url') or ''))
        detail = await connection.call_tool('note_detail', {'note_id': note_id, 'scope': 'full'})
        folder_id = await host.ensure_ideashell_course_folder(
            connection, str(record.metadata.get('category') or '未分类')
        )
        visible = json.dumps(await connection.call_tool('folder_notes', {'folder_id': folder_id}), ensure_ascii=False)
        old_ids = [value for value in (sync.get('legacy_note_ids') or []) if value != note_id]
        lingering = [value for value in old_ids if value in visible]
        retired = []
        if payload.get('retire') is True and lingering:
            trash = await host.ensure_ideashell_course_folder(connection, IDEASHELL_TRASH_FOLDER)
            await connection.call_tool('note_move', {'note_ids': lingering, 'folder_id': trash})
            trash_listing = json.dumps(
                await connection.call_tool('folder_notes', {'folder_id': trash}), ensure_ascii=False
            )
            retired = [value for value in lingering if value in trash_listing]
            if len(retired) == len(lingering):
                sync.pop('retire_error', None)
                record.metadata['ideashell_sync'] = sync
                record.save_metadata()
        text = json.dumps(detail, ensure_ascii=False)
        full = str(detail.get('text') or '') if isinstance(detail, dict) else text
        files = re.findall(r'[\w\-.（）()]+\.(png|jpe?g|webp|gif|pdf|aac|m4a|mp3|wav)\b', full, re.I)
        kinds = {}
        for ext in files:
            kind = 'image' if ext.lower() in {'png', 'jpg', 'jpeg', 'webp', 'gif'} else 'pdf' if ext.lower() == 'pdf' else 'audio'
            kinds[kind] = kinds.get(kind, 0) + 1
        trash = await host.ensure_ideashell_course_folder(connection, IDEASHELL_TRASH_FOLDER)
        trash_listing = json.dumps(await connection.call_tool('folder_notes', {'folder_id': trash}), ensure_ascii=False)
        content_sha256 = hashlib.sha256(ideashell_note_content(detail).strip().encode()).hexdigest()
        return {
            'note_id': note_id,
            'in_course_folder': note_id in visible,
            'old_still_in_course_folder': lingering,
            'content_sha256': content_sha256,
            'retired_now': retired,
            'old_in_trash': [value for value in old_ids if value in trash_listing],
            'memo_count': len(re.findall(r'^\*\*Memo \d+', full, re.M)),
            'attachment_mentions': kinds,
            'attachment_lines': [
                line[:160] for line in full.splitlines() if re.search(r'\.(png|jpe?g|webp|pdf|aac|m4a)\b', line, re.I)
            ][:40],
            'detail': _ideashell_trim(detail),
        }

    @router.post('/api/recordings/{session_id}/ideashell/reconcile')
    @host.recording_operation
    async def reconcile_ideashell_create(session_id: str, payload: dict[str, Any] = Body(...)):
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(404, '没有找到这条录音')
        sync = copy.deepcopy(record.metadata.get('ideashell_sync') or {})
        operation = sync.get('create_operation') or {}
        if operation.get('status') not in {'sending', 'unknown'}:
            raise HTTPException(409, '没有待核对的新建操作')
        note_id = str(payload.get('note_id') or '').strip()
        if not re.fullmatch(r'[a-f0-9]{32}', note_id):
            raise HTTPException(400, '请填写 IdeaShell 中实际存在的笔记 ID')
        try:
            connection = host.ideashell_manager.connection(operation['server_url'])
            result = await connection.call_tool('note_detail', {'note_id': note_id, 'scope': 'full'})
            content = ideashell_note_content(result)
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(502, '核对未完成，保留未知状态：' + str(exc)) from exc
        if not content or hashlib.sha256(content.strip().encode()).hexdigest() != operation['reconcile_digest']:
            raise HTTPException(409, '远端正文与发送时摘要不一致，保留未知状态；请人工核对，不会覆盖远端内容')
        operation.update(status='confirmed', note_id=note_id, reconciled_at=local_now())
        previous_ids = sync.get('note_ids') or ([sync['note_id']] if sync.get('note_id') else [])
        sync['legacy_note_ids'] = list(
            dict.fromkeys([*(sync.get('legacy_note_ids') or []), *(value for value in previous_ids if value != note_id)])
        )
        sync.update(
            note_id=note_id,
            note_ids=[note_id],
            server_url=operation['server_url'],
            folder_id=operation['folder_id'],
            status='partial',
            create_operation=operation,
        )
        if operation.get('image_bindings'):
            sync.update(
                image_bindings=operation['image_bindings'],
                images_total=operation.get('images_total', 0),
                assets_digest=operation.get('assets_digest'),
                content_mode=operation.get('content_mode'),
            )
        record.metadata['ideashell_sync'] = sync
        record.save_metadata()
        return {'linked': True, 'session': record.public(include_segments=False)}

    @router.post("/api/recordings/{session_id}/ideashell/pull")
    @host.recording_operation
    async def pull_recording_summary_from_ideashell(
        session_id: str, payload: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        sync = record.metadata.get("ideashell_sync")
        sync = dict(sync) if isinstance(sync, dict) else {}
        note_id = str(sync.get("note_id") or "")
        if not note_id:
            raise HTTPException(status_code=400, detail="这条笔记尚未推送到 IdeaShell，无法确定远端条目")
        try:
            connection = host.ideashell_manager.connection(
                str(sync.get("server_url") or payload.get("server_url") or "")
            )
            result = await connection.call_tool("note_detail", {"note_id": note_id, "scope": "full"})
            markdown = ideashell_note_content(result)
            summary = record.update_note_summary(
                restore_image_markdown(summary_from_archive(markdown, sync), sync.get('image_bindings')),
                source="ideashell_pull",
            )
            sync.update(
                {
                    "note_id": note_id,
                    "server_url": connection.server_url,
                    "last_pulled_at": local_now(),
                    "status": "synced",
                }
            )
            host.ideashell_auto_push.cancel_edits(record)
            record.metadata["ideashell_sync"] = sync
            record.save_metadata()
            return {
                "synced": True,
                "direction": "pull",
                "note_id": note_id,
                "summary": summary,
                "session": record.public(include_segments=False),
            }
        except (ValueError, RuntimeError, ImportError, ModuleNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"IdeaShell 拉取失败：{exc}") from exc

    for name, value in {
        'IDEASHELL_APPEND_BATCH_BYTES': IDEASHELL_APPEND_BATCH_BYTES,
        'IDEASHELL_TRASH_FOLDER': IDEASHELL_TRASH_FOLDER,
        'nested_string': nested_string,
        'ideashell_note_id': ideashell_note_id,
        'ideashell_folder_id': ideashell_folder_id,
        'ideashell_note_content': ideashell_note_content,
        'ideashell_error_text': ideashell_error_text,
        'ideashell_note_title': ideashell_note_title,
        'ideashell_recording_audio_parts': ideashell_recording_audio_parts,
        'ideashell_audio_preview': ideashell_audio_preview,
        'ideashell_folders': ideashell_folders,
        'ensure_ideashell_course_folder': ensure_ideashell_course_folder,
        'ideashell_connect': ideashell_connect,
        'ideashell_status': ideashell_status,
        'ideashell_oauth_callback': ideashell_oauth_callback,
        'preview_ideashell_push': preview_ideashell_push,
        'auto_push_generated_note': auto_push_generated_note,
        'push_recording_summary_to_ideashell': push_recording_summary_to_ideashell,
        '_ideashell_trim': _ideashell_trim,
        'verify_ideashell_note': verify_ideashell_note,
        'reconcile_ideashell_create': reconcile_ideashell_create,
        'pull_recording_summary_from_ideashell': pull_recording_summary_from_ideashell,
    }.items():
        setattr(host, name, value)

    return router
