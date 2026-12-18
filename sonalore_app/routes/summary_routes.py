"""Note summary, review materials, proposals, title generation, and summary queue routes."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from sonalore_app.ai import AIRequestError
from sonalore_app.ai_activity import track_ai_activity
from sonalore_app.settings import (
    DEFAULT_AI_TITLE_PROMPT,
    DEFAULT_NOTE_ABSTRACT_PROMPT,
    DEFAULT_NOTE_SUMMARY_PROMPT,
)
from sonalore_app.storage import RecordingRecord, local_now

AUTO_RETRY_KINDS = {
    "rate_limit",
    "provider_busy",
    "provider_unavailable",
    "network_dns",
    "network_connect",
    "network_connect_timeout",
    "network_read_timeout",
    "network_transport",
}
MAX_AUTOMATIC_RETRIES = 6
AUTOMATIC_RETRY_LIMITS = {
    "network_connect_timeout": 2,
}
REGION_RETRY_DELAY_SECONDS = 180
REGION_RETRY_WINDOW_SECONDS = 1800

_MATERIAL_DEADLOCK_MARKERS = (
    "补选课件不属于本课程",
    "课件版本改变，旧任务已保留",
    "请先通过“补选本节课件”选择需要完整覆盖的课件",
    "课件原件已改变，请先确认资料版本",
    "来源版本改变",
    "选中的课件无法打开",
)

_FIGURE_DEADLOCK_MARKERS = (
    "本节需要教学配图，但尚未取得合适原图",
    "实际看图后没有合适教学图",
)


def _saved_note_summary(record: RecordingRecord) -> dict[str, Any]:
    summary = record.metadata.get("ai_note_summary")
    return summary if isinstance(summary, dict) else {}


def _has_transcript_text(record: RecordingRecord) -> bool:
    return any(
        str(item.get("corrected") or item.get("raw") or "").strip()
        for item in record.segments
    )


def _task_error_kind(error: str) -> str:
    value = str(error or "").lower()
    if "未授权工具" in value or "material_tool_violation" in value:
        return "material_tool_violation"
    if "agy cli" in value and (value.endswith("interrupted") or ("eligibility check failed" in value and value.endswith("eof"))):
        return "network_transport"
    if "agy 资料会话" in value:
        if "连接中断" in value:
            return "network_transport"
        if "连接超时" in value:
            return "network_connect_timeout"
        if "响应超时" in value:
            return "network_read_timeout"
    if "网络出口地区" in value or "服务地区不可用" in value:
        return "provider_region"
    if any(marker in value for marker in ("nodename nor servname", "name resolution", "dns ")):
        return "network_dns"
    if "达到长度上限" in value or "被截断" in value or "finish_reason" in value:
        return "output_truncated"
    if any(marker in value for marker in ("insufficient_quota", "quota exceeded", "余额不足", "额度耗尽", "配额耗尽", "欠费")):
        return "provider_quota"
    if "429" in value or "限流" in value or "rate limit" in value:
        return "rate_limit"
    if "status=502" in value or "status=503" in value or "status=504" in value or "服务繁忙" in value:
        return "provider_busy"
    if any(
        marker in value
        for marker in ("context length", "maximum context", "input too long", "request too large", "too many tokens", "片段长度", "上下文长度")
    ):
        return "input_too_long"
    if "expecting ',' delimiter" in value or "损坏的 json" in value or "无法解析的 json" in value:
        return "invalid_json"
    if "段落顺序" in value or "不相邻段落" in value or "段落映射" in value:
        return "invalid_segment_mapping"
    return "upstream"


def _summary_phase_progress(record, draft):
    """Show the actual current writing phase, never an earlier plan's 6/6."""
    from sonalore_app.note_checkpoints import checkpoint_draft

    if (record.metadata.get('summary_job') or {}).get('status') != 'completed':
        draft = checkpoint_draft(record) or draft
    value = {
        'phase': str(draft.get('phase') or ''),
        'completed_parts': len(draft.get('parts') or []),
        'total_parts': draft.get('total_parts') or 0,
    }
    if str(draft.get('review_task') or '') and not value['phase'].startswith('识别本节新内容'):
        value.update(completed_parts=0, total_parts=0)
    return value


def _region_retry_delay(attempt: int) -> int | None:
    if attempt < 1 or attempt * REGION_RETRY_DELAY_SECONDS > REGION_RETRY_WINDOW_SECONDS:
        return None
    return REGION_RETRY_DELAY_SECONDS


def _region_wait_message(attempt: int, delay: int) -> str:
    minutes = max(1, round(delay / 60))
    return f"网络出口地区被拒，{minutes} 分钟后自动重试（第 {attempt} 次）；已完成的步骤会保留"


def _error_kind(exc: BaseException) -> str:
    current = exc
    seen = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        kind = getattr(current, "kind", "")
        if kind:
            return str(kind)
        current = current.__cause__
    if isinstance(exc, HTTPException):
        return _task_error_kind(str(exc.detail))
    return str(getattr(exc, "kind", "") or _task_error_kind(str(exc)))


def _may_auto_retry(exc: BaseException) -> bool:
    current, seen = exc, set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if getattr(current, 'retriable', None) is False:
            return False
        current = current.__cause__
    return _error_kind(exc) in AUTO_RETRY_KINDS


def _automatic_retry_limit(exc: BaseException) -> int:
    return AUTOMATIC_RETRY_LIMITS.get(_error_kind(exc), MAX_AUTOMATIC_RETRIES)


def _automatic_retry_delay(attempt: int) -> int:
    return min(300, 15 * (2 ** max(0, attempt - 1)))


def _summary_abstract_pending(record: RecordingRecord) -> bool:
    note = _saved_note_summary(record)
    job = record.metadata.get("summary_job") or {}
    draft = record.metadata.get("ai_note_summary_draft") or {}
    if not note.get("summary") or str(note.get("abstract") or "").strip():
        return False
    if job.get("resume_stage") == "abstract":
        return True
    if draft.get("phase") != "录音库短摘要":
        return False
    try:
        return datetime.fromisoformat(note["updated_at"]) >= datetime.fromisoformat(job["started_at"])
    except (KeyError, TypeError, ValueError):
        return False


def _needs_material_recovery(summary_job: Any, *, markers: tuple[str, ...] = _MATERIAL_DEADLOCK_MARKERS) -> bool:
    if not isinstance(summary_job, dict):
        return False
    if str(summary_job.get("status") or "") not in {"failed", "interrupted", "paused", "cancelled"}:
        return False
    if str(summary_job.get("resume_stage") or "") == "abstract":
        return False
    phase = str((summary_job.get("checkpoint") or {}).get("phase") or "")
    if phase and phase not in {"排队中", "匹配课件", "核对学习范围", "识别本节新内容", "准备配图"}:
        return False
    err = str(summary_job.get("error") or "")
    return any(marker in err for marker in markers)


def _prepare_summary_materials(record: RecordingRecord, payload: dict[str, Any]) -> bool:
    changed = False
    coverage = payload.get('material_coverage', 'lesson')
    selection_meta = record.metadata.get('review_material_selection')
    pending_manual = isinstance(selection_meta, dict) and selection_meta.get('source') == 'manual' and selection_meta.get('pending') is True
    regenerate = payload.get('regenerate') is True
    if regenerate and coverage != 'selected_files' and payload.get('_preserve_review_materials') is not True:
        keep_pending = pending_manual and payload.get('preserve_pending_materials') is True
        if not keep_pending and _has_transcript_text(record):
            if record.metadata.pop('review_material_ids', None) is not None:
                changed = True
            if record.metadata.pop('review_material_selection', None) is not None:
                changed = True
    if isinstance(record.metadata.get('review_material_selection'), dict) and record.metadata['review_material_selection'].get('pending'):
        record.metadata['review_material_selection'] = {**record.metadata['review_material_selection'], 'pending': False}
        changed = True
    return changed


def register_summary_routes(host) -> APIRouter:
    router = APIRouter()

    def _host_region_retry_delay(attempt: int) -> int | None:
        delay = host.REGION_RETRY_DELAY_SECONDS
        window = host.REGION_RETRY_WINDOW_SECONDS
        if attempt < 1 or attempt * delay > window:
            return None
        return delay

    def _host_may_auto_retry(exc: BaseException) -> bool:
        current, seen = exc, set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if getattr(current, 'retriable', None) is False:
                return False
            current = current.__cause__
        return _error_kind(exc) in host.AUTO_RETRY_KINDS

    def _host_automatic_retry_limit(exc: BaseException) -> int:
        return host.AUTOMATIC_RETRY_LIMITS.get(_error_kind(exc), host.MAX_AUTOMATIC_RETRIES)

    @router.get("/api/recordings/{session_id}/summary-status")
    async def summary_status(session_id: str) -> dict[str, Any]:
        job = host.summary_jobs.get(session_id)
        record = host.recording_store.find(session_id)
        if not record:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        draft = record.metadata.get("ai_note_summary_draft") or {}
        progress = _summary_phase_progress(record, draft)
        saved_job = record.metadata.get("summary_job") or {}
        summary = _saved_note_summary(record)
        return {
            "running": bool(job) or session_id in host.background_summary_tasks,
            "status": saved_job.get("status", ""),
            "error": saved_job.get("error", ""),
            "completed_parts": progress['completed_parts'],
            "total_parts": progress['total_parts'],
            "progress_unit": progress.get('unit', '批'),
            "phase": (job or {}).get("phase") or progress['phase'],
            "material_selection": str(draft.get("material_selection") or ""),
            "elapsed_seconds": round(time.monotonic() - job["started"]) if job else 0,
            "has_summary": bool(summary.get("summary")),
        }

    @router.get('/api/recordings/{session_id}/review-materials')
    async def review_material_choices(session_id: str):
        from sonalore_app.course_files import CourseFiles
        from sonalore_app.review_materials import active_file_ids, sanitize_selection

        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(404, '没有找到这次录音')
        items = CourseFiles(host.app_settings).list(record.metadata['category'])
        active = active_file_ids(items)
        selected = sanitize_selection(record.metadata.get('review_material_ids'), items)
        selection_meta = record.metadata.get('review_material_selection')
        selection_source = (
            str(selection_meta.get('source') or '')
            if (selected is not None and isinstance(selection_meta, dict))
            else ''
        )
        return {
            'selected': selected,
            'selection_source': selection_source,
            'material_coverage': str((record.metadata.get('summary_job') or {}).get('material_coverage') or 'lesson'),
            'has_transcript': _has_transcript_text(record),
            'materials': [
                {
                    'id': i['id'],
                    'name': i['name'],
                    'sha256': i['sha256'],
                    'kind': i.get('kind') or '',
                    'created_at': i.get('created_at') or '',
                    'conversion_status': str((i.get('conversion') or {}).get('status') or 'none'),
                }
                for i in items
                if i['id'] in active
            ],
        }

    @router.get('/api/recordings/{session_id}/note-proposal')
    async def get_note_proposal(session_id: str):
        from sonalore_app.review_materials import safe_path

        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(404, '没有找到这次录音')
        ident = (record.metadata.get('ai_note_proposal') or {}).get('task_id', '')
        if not re.fullmatch(r'[a-f0-9]{24}', ident):
            raise HTTPException(404, '没有待采用的候选版本')
        path = safe_path(record.directory, f'.review-notes/{ident}/proposed-note.json')
        if not path.is_file():
            raise HTTPException(404, '候选版本不存在')
        from sonalore_app.note_legacy import without_pdf_fields

        note = json.loads(path.read_text())
        if isinstance(note, dict):
            note = without_pdf_fields(note)
        return {'note': note, 'task_id': ident, 'current_summary': _saved_note_summary(record).get('summary', '')}

    @router.post('/api/recordings/{session_id}/note-proposal/adopt')
    @host.recording_operation
    async def adopt_note_proposal(session_id: str, payload: dict = Body(...)):
        record = host.recording_store.find(session_id)
        proposal = await get_note_proposal(session_id)
        if payload.get('task_id') != proposal['task_id'] or payload.get('expected_summary') != proposal['current_summary']:
            raise HTTPException(409, '正文或候选版本已改变，请重新预览后采用')
        note = proposal['note']
        if not isinstance(note, dict) or not str(note.get('summary') or '').strip():
            raise HTTPException(409, '候选版本正文为空，未采用；原文保持不变')
        record.metadata['ai_note_summary'] = note
        record.metadata.pop('ai_note_proposal', None)
        record.save_note()
        host.ideashell_auto_push.enqueue(record)
        return {'summary': note, 'session': record.public()}

    @router.put('/api/recordings/{session_id}/review-materials')
    @host.recording_operation
    async def save_review_material_choices(session_id: str, payload: dict = Body(...)):
        from sonalore_app.course_files import CourseFiles
        from sonalore_app.review_materials import active_file_ids

        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(404, '没有找到这次录音')
        ids = payload.get('material_ids')
        valid = active_file_ids(CourseFiles(host.app_settings).list(record.metadata['category']))
        if ids is not None and (not isinstance(ids, list) or any(not isinstance(i, str) or i not in valid for i in ids)):
            raise HTTPException(400, '所选课件不属于本课程或已移除')
        if ids is None:
            record.metadata.pop('review_material_ids', None)
            record.metadata.pop('review_material_selection', None)
        else:
            record.metadata['review_material_ids'] = ids
            record.metadata['review_material_selection'] = {'source': 'manual', 'pending': True, 'updated_at': local_now()}
        record.save_metadata()
        return {'saved': True, 'message': '已保存本节课件范围，继续生成时会复用输入不变的阶段'}

    @router.get('/api/recordings/{session_id}/note-assets/{task_id}/{asset}')
    async def note_asset(session_id: str, task_id: str, asset: str):
        from sonalore_app.review_materials import safe_path

        record = host.recording_store.find(session_id)
        if (
            record is None
            or not re.fullmatch(r'(?:legacy-)?[a-f0-9]{24}', task_id)
            or not re.fullmatch(r'fig-[a-f0-9]{16}\.png', asset)
        ):
            raise HTTPException(404, '笔记图片不存在')
        path = safe_path(record.directory, f'.review-notes/{task_id}/assets/{asset}')
        if not path.is_file():
            raise HTTPException(404, '笔记图片不存在')
        return FileResponse(path, media_type='image/png', headers={'Cache-Control': 'private, max-age=31536000, immutable'})

    @router.get('/api/recordings/{session_id}/note-pdfs/{ident}')
    async def download_saved_lesson_pdf(session_id: str, ident: str):
        from sonalore_app.lesson_pdfs import lesson_pdf_path, lesson_pdfs

        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(404, '课堂笔记不存在')
        entry = next((item for item in lesson_pdfs(record) if item['id'] == ident), None)
        if entry is None:
            raise HTTPException(404, '笔记 PDF 不存在')
        return FileResponse(
            lesson_pdf_path(record, ident),
            media_type='application/pdf',
            filename=entry['filename'],
            headers={'Cache-Control': 'no-store'},
        )

    @router.post("/api/recordings/{session_id}/cancel-summary")
    async def cancel_summary(session_id: str) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        background = host.background_summary_tasks.get(session_id)
        if background:
            host.cancel_requested_tasks.add(f"summary:{session_id}")
            background.cancel()
            return {"cancelled": True}
        job = host.summary_jobs.get(session_id)
        if job:
            host.cancel_requested_tasks.add(f"summary:{session_id}")
            job["task"].cancel()
            return {"cancelled": True}
        saved = record.metadata.get("summary_job") if record else None
        if isinstance(saved, dict) and saved.get("status") in {
            "queued",
            "waiting_retry",
            "paused",
            "failed",
            "interrupted",
            "completed_with_errors",
        }:
            saved.update(
                status="cancelled",
                cancel_requested=True,
                error="任务已取消；已完成内容仍然保留",
                updated_at=local_now(),
            )
            record.save_metadata()
            return {"cancelled": True}
        return {"cancelled": False}

    def apply_recording_title(record: RecordingRecord, title: str) -> RecordingRecord:
        updated = host.recording_store.update(record.id, title, str(record.metadata.get("category") or "未分类"))
        summary = updated.metadata.get("ai_note_summary")
        if isinstance(summary, dict) and "title_error" in summary:
            summary.pop("title_error")
            updated.save_metadata()
        return updated

    @router.post("/api/recordings/{session_id}/generate-title")
    @host.recording_operation
    async def generate_title(session_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        note_summary = record.metadata.get("ai_note_summary")
        summary = str(note_summary.get("summary") or "").strip() if isinstance(note_summary, dict) else ""
        if not summary:
            raise HTTPException(status_code=400, detail="请先为这条录音生成详细 AI 总结")
        try:
            config = host.ai_preferences.task_config(
                payload.get("config"),
                course=record.metadata.get("course_settings") or {},
                required_modes=("summary",),
            )
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        settings = host.ai_preferences.read()
        prompt = str(settings.get("title_prompt") or DEFAULT_AI_TITLE_PROMPT).strip()
        try:
            title = await host.generate_recording_title(
                summary,
                prompt,
                config,
                current_title=str(record.metadata.get("title") or ""),
                category=str(record.metadata.get("category") or ""),
            )
            result = {"title": title, "summary": summary, "summary_source": "ai"}
            if payload.get("apply") is True:
                updated = host.apply_recording_title(record, title)
                host.ideashell_edit_push.note_edited(updated)
                result["session"] = updated.public(include_segments=False)
            return result
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (RuntimeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"AI 标题请求失败：{exc}") from exc

    @router.post("/api/recordings/{session_id}/generate-summary")
    @host.recording_operation
    async def generate_library_summary(session_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        if record.metadata.get("status") != "completed":
            raise HTTPException(status_code=400, detail="请等待录音或转写完整结束后再生成详细 AI 总结")
        if not payload.get("_materials_prepared"):
            if _prepare_summary_materials(record, payload):
                record.save_metadata()
        if not _has_transcript_text(record) and not record.metadata.get("review_material_ids"):
            raise HTTPException(status_code=400, detail="录音还没有可用于生成详细 AI 总结的转写内容")
        try:
            config = host.ai_preferences.task_config(
                payload.get("config"),
                course=record.metadata.get("course_settings") or {},
                required_modes=("summary",),
            )
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        config["_note_summary_system_prompt"] = str(
            config.get("_note_summary_system_prompt") or DEFAULT_NOTE_SUMMARY_PROMPT
        ).strip()[:30_000]
        config["_note_summary_custom_prompt"] = str(payload.get("custom_prompt") or "").strip()[:20_000]
        coverage = payload.get('material_coverage', 'lesson')
        if coverage not in {'lesson', 'selected_files'}:
            raise HTTPException(400, '课件覆盖范围无效')
        if coverage == 'selected_files' and not record.metadata.get('review_material_ids'):
            raise HTTPException(400, '请先通过“补选本节课件”选择需要完整覆盖的课件')
        config['_note_material_coverage'] = coverage
        generation_id = str(
            payload.get('_note_generation_id') or (record.metadata.get('summary_job') or {}).get('generation_id') or ''
        )
        if generation_id:
            config['_note_generation_id'] = generation_id
        config["_note_abstract_system_prompt"] = str(
            config.get("_note_abstract_system_prompt") or DEFAULT_NOTE_ABSTRACT_PROMPT
        ).strip()[:20_000]
        previous_body = str((record.metadata.get('ai_note_summary') or {}).get('summary') or '')
        delivery_queued = False
        try:
            summary = await host.build_note_summary(record, config)
            job = host.summary_jobs.get(session_id)
            if job is not None:
                job["phase"] = "AI 取名"
            record.metadata['ai_note_summary_draft'] = {'phase': 'AI 取名', 'parts': {}, 'total_parts': 0}
            record.save_metadata()
            try:
                prompt = str(
                    payload.get("title_prompt")
                    or host.ai_preferences.read().get("title_prompt")
                    or DEFAULT_AI_TITLE_PROMPT
                ).strip()
                title = await host.generate_recording_title(
                    summary["summary"],
                    prompt,
                    config,
                    current_title=str(record.metadata.get("title") or ""),
                    category=str(record.metadata.get("category") or ""),
                )
                record = host.apply_recording_title(record, title)
                summary = record.metadata["ai_note_summary"]
            except Exception as exc:
                record = host.recording_store.find(session_id) or record
                summary = record.metadata["ai_note_summary"]
                summary["title_error"] = str(exc)
                record.save_metadata()
            record.metadata.pop('ai_note_summary_draft', None)
            record.save_metadata()
            host.ideashell_auto_push.enqueue(record, generation_id)
            delivery_queued = True
            return {"summary": summary, "session": record.public(include_segments=False)}
        except ValueError as exc:
            from sonalore_app.fast_note import ProposalKept

            if isinstance(exc, ProposalKept):
                record = host.recording_store.find(session_id) or record
                record.metadata.pop('ai_note_summary_draft', None)
                record.save_metadata()
                return {
                    "summary": {**_saved_note_summary(record), "proposal_kept": True},
                    "session": record.public(include_segments=False),
                }
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (RuntimeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"AI 总结请求失败：{exc}") from exc
        finally:
            current = host.recording_store.find(session_id) or record
            body = str((current.metadata.get('ai_note_summary') or {}).get('summary') or '')
            if not delivery_queued and body.strip() and body != previous_body:
                receipt = generation_id or 'saved-' + hashlib.sha256(body.encode()).hexdigest()
                host.ideashell_auto_push.enqueue(current, receipt)

    def summary_queue() -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        limit = host.SUMMARY_QUEUE_CONCURRENCY
        if (
            host._summary_queue_semaphore is None
            or host._summary_queue_loop is not loop
            or getattr(host._summary_queue_semaphore, "_qwen_limit", None) != limit
        ):
            host._summary_queue_semaphore = asyncio.Semaphore(limit)
            host._summary_queue_loop = loop
            host._summary_queue_semaphore._qwen_limit = limit
            host.summary_queue_order.clear()
        return host._summary_queue_semaphore

    def summary_queue_position(session_id: str) -> int:
        return host.summary_queue_order.index(session_id) + 1 if session_id in host.summary_queue_order else 0

    def start_summary_job(record: RecordingRecord, payload: dict[str, Any], *, automatic: bool = False) -> None:
        session_id = record.id
        running = host.background_summary_tasks.get(session_id)
        if running is not None:
            if not running.done():
                return
            host.background_summary_tasks.pop(session_id, None)
        direct = host.summary_jobs.get(session_id)
        if direct is not None:
            direct_task = direct.get('task') if isinstance(direct, dict) else None
            if direct_task is not None and not direct_task.done():
                return
            host.summary_jobs.pop(session_id, None)
        stream = getattr(host, 'course_stream_manager', None)
        stream = stream.jobs.get(session_id) if stream else None
        dependency = (
            stream.task
            if stream and stream.task and not stream.task.done() and stream.record.metadata.get('status') == 'completed'
            else host.background_ai_tasks.get(f"refinement:{session_id}")
        )
        if dependency is not None and dependency.done():
            dependency = None
        if dependency:
            if stream is not None and dependency is stream.task:
                record = stream.record
            else:
                record = host.background_ai_records.get(f'refinement:{session_id}', record)
        else:
            host.require_recording_available(session_id, owner=asyncio.current_task())
        try:
            host._remember_ai_keys(payload.get("config"))
            payload = {
                **payload,
                "config": host.ai_preferences.task_config(
                    payload.get("config"),
                    course=record.metadata.get("course_settings") or {},
                    required_modes=("summary",),
                ),
            }
        except (OSError, ValueError) as exc:
            if os.getenv("SONALORE_TESTING") != "1":
                record.metadata.setdefault('summary_job', {}).update(
                    status='failed', error=str(exc), error_kind='configuration', updated_at=local_now()
                )
                record.save_metadata()
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        host.cancel_requested_tasks.discard(f"summary:{session_id}")
        resume_abstract = bool(payload.get("_resume_abstract")) and _summary_abstract_pending(record)
        previous = record.metadata.get("summary_job") or {}
        regenerate = payload.get('regenerate') is True
        generation_id = uuid.uuid4().hex if regenerate else str(previous.get('generation_id') or '')
        _prepare_summary_materials(record, payload)
        payload = {**payload, '_note_generation_id': generation_id, '_materials_prepared': True}
        if regenerate:
            record.metadata.pop('ai_note_summary_draft', None)
        previous_error = previous.get("error") or previous.get("previous_error") or ""
        record.metadata["summary_job"] = {
            "status": "queued",
            "automatic": automatic,
            "started_at": local_now(),
            "error": "",
            "auto_retry_count": 0,
            "retry_in_seconds": 0,
            "pause_requested": False,
            "resume_stage": "abstract" if resume_abstract else "",
            "figures_pending": False,
            "figures_pending_reason": "",
            "previous_error": previous_error,
            "checkpoint": {} if regenerate else copy.deepcopy(previous.get('checkpoint') or {}),
            "generation_id": generation_id,
            "custom_prompt": str(payload.get('custom_prompt') or '')[:20_000],
            "material_coverage": payload.get('material_coverage', 'lesson'),
            "waiting_for": "correction" if dependency else "",
        }
        record.save_metadata()

        async def execute() -> None:
            automatic_attempt = 0
            region_attempt = 0
            continue_abstract = resume_abstract

            def save_state(status: str, error: str = "", **values: Any) -> None:
                current = host.recording_store.find(session_id)
                if current is not None:
                    current.metadata.setdefault("summary_job", {}).update(
                        status=status, error=error, updated_at=local_now(), **values
                    )
                    current.save_metadata()

            try:
                while True:
                    try:
                        save_state("running", error_kind="", retry_in_seconds=0, waiting_for="")
                        result = await (
                            host.generate_library_summary_abstract(session_id, payload)
                            if continue_abstract
                            else host.generate_library_summary(session_id, payload)
                        )
                        note_result = result.get('summary') or {}
                        figure_state = {
                            "figures_pending": bool(note_result.get("figures_pending")),
                            "figures_pending_reason": str(note_result.get("figures_pending_reason") or ""),
                        }
                        abstract_error = (result.get("summary") or {}).get("abstract_error")
                        if abstract_error:
                            abstract_kind = _task_error_kind(str(abstract_error))
                            if abstract_kind in AUTO_RETRY_KINDS:
                                continue_abstract = True
                                save_state("running", resume_stage="abstract")
                                raise AIRequestError(str(abstract_error), kind=abstract_kind, retriable=True)
                            save_state(
                                "completed_with_errors",
                                str(abstract_error),
                                resume_stage="abstract",
                                retry_in_seconds=0,
                                auto_retry_count=automatic_attempt,
                                **figure_state,
                            )
                            return
                        save_state(
                            "completed",
                            error_kind="",
                            auto_retry_count=automatic_attempt,
                            retry_in_seconds=0,
                            resume_stage="",
                            **figure_state,
                        )
                        return
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        error = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
                        error_kind = _error_kind(exc)
                        if error_kind == "upstream" or not error_kind:
                            error_kind = _task_error_kind(error)
                        if error_kind == "provider_region":
                            region_attempt += 1
                            delay = host._region_retry_delay(region_attempt)
                            if delay is not None:
                                save_state(
                                    "waiting_retry",
                                    _region_wait_message(region_attempt, delay),
                                    error_kind=error_kind,
                                    region_retry_count=region_attempt,
                                    retry_in_seconds=delay,
                                    last_region_error=error[:500],
                                )
                                await host.asyncio.sleep(delay)
                                continue
                            save_state(
                                "failed",
                                f"{error}（已每 {REGION_RETRY_DELAY_SECONDS // 60} 分钟自动重试 {region_attempt - 1} 次，"
                                f"共 {REGION_RETRY_WINDOW_SECONDS // 60} 分钟仍被拒）",
                                error_kind=error_kind,
                                region_retry_count=region_attempt - 1,
                                retry_in_seconds=0,
                            )
                            return
                        automatic_attempt += 1
                        if host._may_auto_retry(exc) and automatic_attempt <= host._automatic_retry_limit(exc):
                            delay = host._automatic_retry_delay(automatic_attempt)
                            save_state(
                                "waiting_retry",
                                error,
                                error_kind=error_kind,
                                auto_retry_count=automatic_attempt,
                                retry_in_seconds=delay,
                            )
                            await host.asyncio.sleep(delay)
                            continue
                        save_state(
                            "interrupted" if isinstance(exc, HTTPException) and exc.status_code == 409 else "failed",
                            error,
                            error_kind=error_kind,
                            auto_retry_count=automatic_attempt,
                            retry_in_seconds=0,
                        )
                        return
            except asyncio.CancelledError:
                current = host.recording_store.find(session_id)
                job = current.metadata.get("summary_job") if current is not None else {}
                task_id = f"summary:{session_id}"
                paused = task_id in host.pause_requested_tasks or (
                    isinstance(job, dict) and bool(job.get("pause_requested"))
                )
                host.pause_requested_tasks.discard(task_id)
                save_state(
                    "paused" if paused else "cancelled" if task_id in host.cancel_requested_tasks else "interrupted",
                    "生成已暂停，已完成内容保留，可以继续" if paused else "生成已中断，已完成内容保留，可以重新生成",
                    error_kind="paused" if paused else "cancelled" if task_id in host.cancel_requested_tasks else "service_interrupted",
                    retry_in_seconds=0,
                    pause_requested=False,
                )
                raise
            finally:
                host.background_summary_tasks.pop(session_id, None)
                host.schedule_memory_cleanup()

        async def run() -> None:
            try:
                if dependency:
                    await asyncio.shield(asyncio.gather(dependency, return_exceptions=True))
                gate = summary_queue()
                host.summary_queue_order.append(session_id)
                async with gate:
                    if session_id in host.summary_queue_order:
                        host.summary_queue_order.remove(session_id)
                    with track_ai_activity(f"summary:{session_id}"):
                        await execute()
            finally:
                if session_id in host.summary_queue_order:
                    host.summary_queue_order.remove(session_id)

        task = asyncio.create_task(run())
        host.background_summary_tasks[session_id] = task

        def cleanup(done: asyncio.Task[Any]) -> None:
            if host.background_summary_tasks.get(session_id) is done:
                host.background_summary_tasks.pop(session_id, None)
                if done.cancelled():
                    current = record if dependency and not dependency.done() else host.recording_store.find(session_id)
                    if current is not None:
                        job = current.metadata.setdefault("summary_job", {})
                        task_id = f"summary:{session_id}"
                        paused = task_id in host.pause_requested_tasks or bool(job.get("pause_requested"))
                        host.pause_requested_tasks.discard(task_id)
                        job.update(
                            status="paused" if paused else "cancelled" if task_id in host.cancel_requested_tasks else "interrupted",
                            error="生成已暂停，可以继续" if paused else "生成已取消，可以重新生成" if task_id in host.cancel_requested_tasks else "生成已中断，已完成内容保留，可以继续",
                            error_kind="paused" if paused else "cancelled" if task_id in host.cancel_requested_tasks else "service_interrupted",
                            pause_requested=False,
                            retry_in_seconds=0,
                            updated_at=local_now(),
                        )
                        current.save_metadata()

        task.add_done_callback(cleanup)

    @router.post("/api/recordings/{session_id}/summary-jobs")
    async def create_summary_job(session_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        if record.metadata.get("status") != "completed":
            raise HTTPException(status_code=409, detail="请先结束并保存录音")
        if not isinstance(payload.get("config"), dict):
            raise HTTPException(status_code=400, detail="AI 配置格式无效")
        if 'regenerate' in payload and type(payload['regenerate']) is not bool:
            raise HTTPException(status_code=400, detail='重新生成标记必须是布尔值')
        payload = {
            **payload,
            'regenerate': payload.get('regenerate', bool(_saved_note_summary(record).get('summary'))),
            '_preserve_review_materials': payload.get('preserve_review_materials') is True,
        }
        host.start_summary_job(record, payload)
        return {"accepted": True, "session_id": session_id}

    @router.post("/api/recordings/{session_id}/generate-summary-abstract")
    @host.recording_operation
    async def generate_library_summary_abstract(
        session_id: str, payload: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Retry only the short library abstract while preserving the full Markdown note."""
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        try:
            config = host.ai_preferences.task_config(
                payload.get("config"),
                course=record.metadata.get("course_settings") or {},
                required_modes=("summary",),
            )
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        config["_note_abstract_system_prompt"] = str(
            config.get("_note_abstract_system_prompt") or DEFAULT_NOTE_ABSTRACT_PROMPT
        ).strip()[:20_000]
        completes_saved_job = _summary_abstract_pending(record)
        try:
            summary = await host.regenerate_note_abstract(record, config)
            if completes_saved_job:
                record.metadata.pop("ai_note_summary_draft", None)
                record.metadata.setdefault("summary_job", {}).update(
                    status="completed",
                    error="",
                    error_kind="",
                    resume_stage="",
                    retry_in_seconds=0,
                    updated_at=local_now(),
                )
                record.save_metadata()
            return {"summary": summary, "session": record.public(include_segments=False)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (RuntimeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"AI 录音库短摘要请求失败：{exc}") from exc

    @router.put("/api/recordings/{session_id}/summary")
    @host.recording_operation
    async def save_recording_summary(session_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        if record.metadata.get("summary_job", {}).get("status") in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="AI 总结仍在生成，草稿已保留，请生成完成后重试保存")
        current = str(_saved_note_summary(record).get("summary") or "")
        if "expected_summary" in payload and str(payload["expected_summary"]).strip() != current.strip():
            if str(payload.get("summary") or "").strip() != current.strip():
                return JSONResponse(
                    status_code=409,
                    content={
                        "detail": "这份总结已在其他页面或任务中更新，请核对后再保存当前版本",
                        "current_summary": current,
                    },
                )
        try:
            summary = record.update_note_summary(str(payload.get("summary") or ""))
            host.ideashell_edit_push.note_edited(record)
            return {"summary": summary, "session": record.public(include_segments=False)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    for name, value in {
        'AUTO_RETRY_KINDS': AUTO_RETRY_KINDS,
        'MAX_AUTOMATIC_RETRIES': MAX_AUTOMATIC_RETRIES,
        'AUTOMATIC_RETRY_LIMITS': AUTOMATIC_RETRY_LIMITS,
        'REGION_RETRY_DELAY_SECONDS': REGION_RETRY_DELAY_SECONDS,
        'REGION_RETRY_WINDOW_SECONDS': REGION_RETRY_WINDOW_SECONDS,
        '_MATERIAL_DEADLOCK_MARKERS': _MATERIAL_DEADLOCK_MARKERS,
        '_FIGURE_DEADLOCK_MARKERS': _FIGURE_DEADLOCK_MARKERS,
        '_saved_note_summary': _saved_note_summary,
        '_has_transcript_text': _has_transcript_text,
        '_task_error_kind': _task_error_kind,
        '_summary_phase_progress': _summary_phase_progress,
        '_region_retry_delay': _host_region_retry_delay,
        '_region_wait_message': _region_wait_message,
        '_error_kind': _error_kind,
        '_may_auto_retry': _host_may_auto_retry,
        '_automatic_retry_limit': _host_automatic_retry_limit,
        '_automatic_retry_delay': _automatic_retry_delay,
        '_summary_abstract_pending': _summary_abstract_pending,
        '_needs_material_recovery': _needs_material_recovery,
        '_prepare_summary_materials': _prepare_summary_materials,
        'summary_status': summary_status,
        'review_material_choices': review_material_choices,
        'get_note_proposal': get_note_proposal,
        'adopt_note_proposal': adopt_note_proposal,
        'save_review_material_choices': save_review_material_choices,
        'note_asset': note_asset,
        'download_saved_lesson_pdf': download_saved_lesson_pdf,
        'cancel_summary': cancel_summary,
        'apply_recording_title': apply_recording_title,
        'generate_title': generate_title,
        'generate_library_summary': generate_library_summary,
        'summary_queue': summary_queue,
        'summary_queue_position': summary_queue_position,
        'start_summary_job': start_summary_job,
        'create_summary_job': create_summary_job,
        'generate_library_summary_abstract': generate_library_summary_abstract,
        'save_recording_summary': save_recording_summary,
    }.items():
        setattr(host, name, value)

    return router
