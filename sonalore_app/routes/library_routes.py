"""Recording library, category management, and PDF-AI job routes."""
from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import StreamingResponse

from sonalore_app.categories import change_category
from sonalore_app.pdf_ai import find_mineru_binary
from sonalore_app.request_security import service_header
from sonalore_app.shared_library import discover_courses
from sonalore_app.storage import safe_component


def register_library_routes(host) -> APIRouter:
    router = APIRouter()

    @router.get("/api/library")
    async def recording_library(
        request: Request = None,
        category: str = '',
        date: str = '',
        offset: int = 0,
        limit: int = 0,
        include_settings: bool = True,
        ids: str = '',
        chapter: str = '',
    ):
        from sonalore_app.library_query import conditional, listing

        if offset < 0 or not 0 <= limit <= 100 or len(chapter) > 120 or (date and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date)):
            raise HTTPException(400, '分页或日期参数无效')
        discover_courses(host.app_settings)
        visit = (
            getattr(host.recording_store, 'iter_list_items', None)
            or getattr(host.recording_store, 'iter_records', host.recording_store.list_records)
        )

        def restored_records():
            for record in visit():
                ident = record.get('id') if isinstance(record, dict) else record.id
                if (
                    host.recording_discard.results.get(ident, {}).get('status') == 'discarded'
                    and host.recording_discard.reconcile_restored(ident)
                ):
                    restored = host.recording_store.find(ident)
                    if restored is not None:
                        record = restored.list_item() if isinstance(record, dict) else restored
                yield record

        records = restored_records()
        if ids:
            wanted = ids.split(',')
            if len(wanted) > 100 or any(not re.fullmatch(r'[A-Za-z0-9_-]{6,80}', value) for value in wanted):
                raise HTTPException(400, '录音编号列表无效')
            selected_ids = set(wanted)
            records = (
                record
                for record in records
                if (record.get('id') if isinstance(record, dict) else record.id) in selected_ids
            )
        payload = {
            **(host.app_settings.public() if include_settings else {'categories': host.app_settings.categories}),
            **listing(records, category, date, offset, limit, chapter),
        }
        return conditional(payload, request) if request is not None else payload

    @router.get("/api/library/events")
    async def library_events(request: Request):
        if host.service_draining:
            raise HTTPException(503, '服务正在退出')
        return StreamingResponse(
            host.library_watch.events(request),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.put("/api/library/settings")
    async def update_library_settings(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            requested_root = str(payload.get("storage_root") or "")
            requested_path = Path(requested_root).expanduser()
            same_root = requested_path.is_absolute() and requested_path.resolve() == host.app_settings.storage_root.resolve()
            if not same_root:
                tasks = [
                    *host.background_summary_tasks.values(),
                    *host.background_ai_tasks.values(),
                    *host.finalization_tasks.values(),
                    *host.pdf_ai_background_tasks.values(),
                    *host.course_file_api.tasks.values(),
                    *host.upload_jobs.tasks.values(),
                ]
                if (
                    host.record_operations
                    or host.running_batch_ids
                    or host.model_manager.active_jobs
                    or host.service_mutations > 1
                    or host.course_file_api.lock.locked()
                    or host.pdf_ai_lock.locked()
                    or any(not task.done() for task in tasks)
                    or host.knowledge_service.job_manager._active_job_id
                    or host.knowledge_service.job_manager._queue.qsize()
                    or any(
                        record.metadata.get("status") in {"active", "processing"}
                        for record in host.recording_store.list_records()
                    )
                ):
                    raise ValueError("录音或后台任务仍在处理，请完成或暂停后再修改资料库位置")
            migrate = payload.get("migrate", True) is not False
            migration: dict[str, Any] = {
                "source_root": str(host.app_settings.storage_root),
                "storage_root": str(host.app_settings.storage_root),
                "migrated_records": 0,
                "migrated_files": 0,
                "skipped": [],
            }
            if migrate:
                migration = host.app_settings.migrate_storage_root(requested_root)
            else:
                host.app_settings.set_storage_root(requested_root)
            raw_categories = payload.get("categories")
            if isinstance(raw_categories, list):
                for category in raw_categories:
                    host.app_settings.add_category(str(category))
            host.recording_store.refresh()
            if not same_root:
                host.course_stream_manager.jobs.clear()
                for session in host.live_sessions.values():
                    session.recording = None
                host.live_sessions.clear()
            host.library_watch.publish()
            return {**host.app_settings.public(), "migration": migration}
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/library/choose-root")
    async def choose_library_root(request: Request) -> dict[str, Any]:
        """Open the native system folder picker for the local web app."""
        if not request.headers.get("origin") and not service_header(request.headers, "client"):
            raise HTTPException(status_code=403, detail="请从本机工作台操作")
        from sonalore_app.desktop import DialogBusyError, _DIALOG_LOCK, choose_folder

        if _DIALOG_LOCK.locked():
            raise HTTPException(status_code=409, detail="已有系统文件选择窗口正在打开，请先完成或取消当前选择")
        if sys.platform not in {"win32", "darwin"}:
            raise HTTPException(status_code=400, detail="当前系统没有可用的原生文件夹选择器，请直接填写绝对路径")
        try:
            selected = await asyncio.to_thread(choose_folder, "选择 SonaLore 资料库位置", host.app_settings.storage_root)
        except DialogBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not selected:
            return {"cancelled": True}
        return {"cancelled": False, "storage_root": str(Path(selected).expanduser().resolve())}

    def _pdf_ai_job_snapshot(job: dict[str, Any]) -> dict[str, Any]:
        return host.pdf_jobs.snapshot(job)

    @router.post("/api/pdf-ai/choose-files")
    async def choose_pdf_ai_files(request: Request) -> dict[str, Any]:
        """Open the native PDF picker (Finder on macOS, Explorer on Windows)."""
        if not request.headers.get("origin") and not service_header(request.headers, "client"):
            raise HTTPException(status_code=403, detail="请从本机工作台操作")
        from sonalore_app.desktop import DialogBusyError, _DIALOG_LOCK, choose_pdf_files

        if _DIALOG_LOCK.locked():
            raise HTTPException(status_code=409, detail="已有系统文件选择窗口正在打开，请先完成或取消当前选择")
        if sys.platform not in {"win32", "darwin"}:
            raise HTTPException(status_code=400, detail="当前系统没有可用的原生 PDF 选择器")
        try:
            paths = await asyncio.to_thread(choose_pdf_files, "选择需要生成 AI 友好版本的 PDF")
        except DialogBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"cancelled": not paths, "paths": paths}

    @router.get("/api/pdf-ai/jobs/current")
    async def current_pdf_ai_job() -> dict[str, Any]:
        if not host.pdf_ai_jobs:
            return {"job": None, "mineru_available": find_mineru_binary() is not None}
        latest = max(host.pdf_ai_jobs.values(), key=lambda item: item.get("created_at", 0))
        return {
            "job": host._pdf_ai_job_snapshot(latest),
            "mineru_available": find_mineru_binary() is not None,
        }

    @router.get("/api/pdf-ai/jobs/{job_id}")
    async def pdf_ai_job_status(job_id: str) -> dict[str, Any]:
        job = host.pdf_ai_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="没有找到这个 PDF 转换任务")
        return host._pdf_ai_job_snapshot(job)

    @router.post("/api/pdf-ai/jobs")
    async def start_pdf_ai_job(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            return host.pdf_jobs.start(payload.get("paths"))
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/api/library/categories")
    async def create_library_category(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="分类名称不能为空")
        return {"category": host.app_settings.add_category(name), **host.app_settings.public()}

    def change_library_category(category: str, name: str | None = None) -> dict[str, Any]:
        affected = {category, "未分类" if name is None else name}
        records = [
            record
            for record in host.recording_store.list_records()
            if record.metadata.get("category") in affected
        ]
        if (
            host.service_mutations > 1
            or host.course_file_api.lock.locked()
            or host.model_manager.active_jobs
            or any(not task.done() for task in host.pdf_ai_background_tasks.values())
            or any(key[0] in affected and not task.done() for key, task in host.course_file_api.tasks.items())
            or any(
                host.recording_is_busy(record.id) or record.metadata.get("status") in {"active", "processing"}
                for record in records
            )
        ):
            raise HTTPException(409, "资料或录音仍在处理，请完成或暂停相关任务后再修改分类")
        try:
            with host.review_library.transaction():
                host.review_library.reclassify(category, "未分类" if name is None else name)
                result = host.change_category(host.app_settings, host.recording_store, category, name)
        except (ValueError, OSError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        if name != category:
            try:
                host.yuketang_service.store.rename_category(category, name)
            except (OSError, ValueError) as exc:
                print(f"雨课堂课程绑定未能随分类更新：{exc}", flush=True)
        for record in records:
            if name != category and record.metadata.get("category") == category:
                host.ideashell_edit_push.note_edited(host.recording_store.find(record.id))
            host.course_stream_manager.jobs.pop(record.id, None)
            session = host.live_sessions.pop(record.id, None)
            if session is not None:
                session.recording = None
        host.course_file_api.previews = {
            key: preview
            for key, preview in host.course_file_api.previews.items()
            if preview.get("category") not in affected
        }
        return {**host.app_settings.public(), **result}

    @router.post("/api/library/categories/rename")
    async def rename_library_category(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        host.course_file_api.guard(request)
        return host.change_library_category(str(payload.get("category") or ""), str(payload.get("name") or "").strip())

    @router.post("/api/library/categories/delete")
    async def delete_library_category(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        host.course_file_api.guard(request)
        return host.change_library_category(str(payload.get("category") or ""))

    @router.put("/api/library/category-profile")
    async def update_category_profile(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        category = str(payload.get("category") or "").strip()
        if not category:
            raise HTTPException(status_code=400, detail="请先填写课程分类")
        try:
            profile = host.app_settings.save_category_profile(category, payload)
            return {
                "category": safe_component(category, "未分类"),
                "profile": profile,
                **host.app_settings.public(),
            }
        except (ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    for name, value in {
        'recording_library': recording_library,
        'library_events': library_events,
        'update_library_settings': update_library_settings,
        'choose_library_root': choose_library_root,
        '_pdf_ai_job_snapshot': _pdf_ai_job_snapshot,
        'choose_pdf_ai_files': choose_pdf_ai_files,
        'current_pdf_ai_job': current_pdf_ai_job,
        'pdf_ai_job_status': pdf_ai_job_status,
        'start_pdf_ai_job': start_pdf_ai_job,
        'create_library_category': create_library_category,
        'change_library_category': change_library_category,
        'rename_library_category': rename_library_category,
        'delete_library_category': delete_library_category,
        'update_category_profile': update_category_profile,
    }.items():
        setattr(host, name, value)

    return router
