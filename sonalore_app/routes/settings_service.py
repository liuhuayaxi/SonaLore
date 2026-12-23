"""Settings, AI/MinerU configuration, service control, standby, and page routes."""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from sonalore_app.api_protocol import api_mode
from sonalore_app.asr_providers import get_asr_settings
from sonalore_app.context_budget import DEFAULT_CONTEXT_WINDOW
from sonalore_app.ideashell_auto_push import PENDING
from sonalore_app.library_layout import INDEX, metadata_path
from sonalore_app.mineru_settings import CHOICES, DEFAULT_MINERU_SETTINGS, mineru_settings, runtime_info
from sonalore_app.paths import PRIVATE_ROOT
from sonalore_app.pdf_ai import find_mineru_binary
from sonalore_app.request_security import http_request_allowed, service_header
from sonalore_app.settings import (
    DEFAULT_AI_SYSTEM_PROMPT,
    DEFAULT_AI_TITLE_PROMPT,
    DEFAULT_ASR_PARAMS,
    DEFAULT_LIVE_PARAMS,
    DEFAULT_NOTE_ABSTRACT_PROMPT,
    DEFAULT_NOTE_SUMMARY_PROMPT,
)


def register_settings_service(host) -> tuple[APIRouter, APIRouter]:
    """Build API router and page router for settings, health, standby, and service control."""
    api_router = APIRouter()
    page_router = APIRouter()

    missed_deadlines = {}

    def stalled_pushes():
        return getattr(host.ideashell_auto_push, 'stalled', ())

    def standby_blockers():
        """Report only operation names, so idle diagnostics never include note data."""
        tasks = [
            *host.background_summary_tasks.values(),
            *host.background_ai_tasks.values(),
            *host.finalization_tasks.values(),
            *host.pdf_ai_background_tasks.values(),
            *host.course_file_api.tasks.values(),
            *host.upload_jobs.tasks.values(),
            *host.recording_discard.tasks.values(),
        ]
        tasks.extend(job.task for job in host.course_stream_manager.jobs.values() if job.task is not None)
        tasks.extend(
            task for task in [host.smartclass_service.job, host.smartclass_service.catalog_job] if task is not None
        )
        tasks.extend(host.smartclass_service.platform_workers)
        tasks.extend(
            connection._connect_task
            for connection in host.ideashell_manager.connections.values()
            if connection._connect_task is not None
        )
        intelligence = host.intelligence_router.intelligence_service
        tasks.extend([*intelligence._running_tasks.values(), *intelligence._debounce_tasks.values()])
        checks = {
            'recording_operation': bool(host.record_operations),
            'batch': bool(host.running_batch_ids),
            'classroom_chat': bool(host.classroom_chat_running),
            'mutation': bool(host.service_mutations),
            'inference': bool(host.model_manager.active_jobs or host.model_manager.connected_clients),
            'backup': bool(host.backup_manager.busy or host.backup_manager.downloads or host.drive_backup_manager.busy),
            'authorization': bool(host.drive_backup_manager.pending_auth),
            'temporary_course_login': bool(
                host.smartclass_service.status.get('temporary_login')
                and host.smartclass_service.status.get('authenticated')
            ),
            'course_file': host.course_file_api.lock.locked(),
            'pdf': host.pdf_ai_lock.locked(),
            'yuketang': bool(host.yuketang_service.running),
            'knowledge': bool(
                host.knowledge_service.job_manager._active_job_id
                or host.knowledge_service.job_manager._queue.qsize()
                or host.knowledge_coordinator.checking
                or host.knowledge_coordinator.dirty
                or host.knowledge_coordinator.pending
            ),
            'background_task': any(not task.done() for task in tasks),
            'recording': bool(
                host.recording_store.active and host.recording_store.active.metadata.get('status') == 'active'
            ),
            # Due retries too: standby would wake for them again immediately.
            'ideashell_push': any(
                item['status'] == 'running'
                or (item['status'] in PENDING and item['id'] not in stalled_pushes()
                    and item.get('next_attempt', 0) <= time.time())
                for item in host.ideashell_auto_push.items
            ),
            'publication': host.sharingnotes_publisher.busy,
        }
        from sonalore_app.standby_state import companion_ready

        companion = os.getenv('SHARINGNOTES_COMPANION_PLIST')
        if companion and Path(companion).expanduser().is_file():
            checks['publication'] = checks['publication'] or not companion_ready(
                host.sharingnotes_state() / 'companion.json',
                PRIVATE_ROOT / 'services/mode.json',
                os.getpid(),
            )
        return [name for name, busy in checks.items() if busy]

    def can_enter_standby():
        return not host.standby_blockers()

    def standby_context():
        from sonalore_app.database import _RAW_OS_SCANDIR, _raw_is_dir
        from sonalore_app.standby_state import next_wake

        root = host.app_settings.storage_root
        # Watch the user's library directories (and sonalore.db via http_runtime),
        # not the repo root or PRIVATE_ROOT where logs/locks churn unrelated to UI.
        watch = [root]
        if _raw_is_dir(root):
            try:
                with _RAW_OS_SCANDIR(os.fspath(root)) as entries:
                    for entry in entries:
                        if entry.name.startswith('.'):
                            continue
                        try:
                            if not entry.is_dir():
                                continue
                        except OSError:
                            continue
                        course = Path(entry.path)
                        watch.extend([course, course / 'AI友好型', metadata_path(course, INDEX), course / '上课录音'])
                        rec_dir = course / '上课录音'
                        if _raw_is_dir(rec_dir):
                            try:
                                with _RAW_OS_SCANDIR(os.fspath(rec_dir)) as rec_entries:
                                    for rec_entry in rec_entries:
                                        try:
                                            if rec_entry.is_dir():
                                                watch.append(Path(rec_entry.path))
                                        except OSError:
                                            pass
                            except OSError:
                                pass
            except OSError:
                pass
        deadlines = {}
        drive = host.drive_backup_manager
        drive_due = drive.standby_due_at()
        if drive_due is not None:
            deadlines['drive'] = drive_due
        for item in host.ideashell_auto_push.items:
            if item['status'] in PENDING and item.get('next_attempt') and item['id'] not in stalled_pushes():
                deadlines['push:' + item['id']] = item['next_attempt']
        backlog = set(host.recording_store.remote_backlog_ids())
        clips = 0
        for directory in host.recording_store.recording_directories():
            try:  # Transcripts are not needed, and decoding them all blocks the event loop.
                saved = json.loads((directory / 'session.json').read_text(encoding='utf-8'))
                package = (saved.get('ai_note_summary') or {}).get('review_package')
                if str(saved.get('id')) in backlog:
                    clips += len(saved.get('pending_segments') or {})
            except (OSError, ValueError, AttributeError):
                continue
            if package and _raw_is_dir(directory / str(package) / 'assets'):
                watch.append(directory / str(package) / 'assets')
        if backlog:
            # The running service retries these on its own, so they are overdue by
            # now. The count makes any progress start a new, short wait.
            deadlines[f'remote-backlog:{clips}'] = time.time()
        intelligence = host.intelligence_router.intelligence_service
        for _, rows in intelligence._note_job_index.records(intelligence.store):
            for row in rows:
                job = row.get('job') or {}
                if not row.get('locked') and row.get('status') == 'failed' and job.get('retryable') and job.get('next_retry_at'):
                    deadlines['note-retry:' + str(row.get('id', ''))] = float(job['next_retry_at'])
        # A restored service resumes the real backup schedule, while standby itself
        # may sleep past it when nothing changed since the last clean backup.
        wakes = {**deadlines, 'drive': drive.standby_wake_at()} if drive_due is not None else deadlines
        wake_at, missed = next_wake(wakes, missed_deadlines, time.time())
        return {
            'watch_dirs': [str(path) for path in watch if _raw_is_dir(path)],
            'knowledge_stamps': dict(host.knowledge_coordinator.stamps),
            'wake_at': wake_at,
            'missed_deadlines': missed,
            'deadlines': deadlines,
            'drive_changed': drive.changed,
        }

    def restore_standby_context(metadata):
        host.knowledge_coordinator.stamps.update(metadata.get('knowledge_stamps', {}))
        missed_deadlines.update(metadata.get('missed_deadlines') or {})

    def schedule_memory_cleanup():
        from sonalore_app.runtime_memory import schedule_idle_reclaim

        def is_idle():
            tasks = [
                *host.background_summary_tasks.values(),
                *host.background_ai_tasks.values(),
                *host.finalization_tasks.values(),
            ]
            return (
                not host.record_operations
                and not host.running_batch_ids
                and not host.model_manager.active_jobs
                and not host.knowledge_service.job_manager._active_job_id
                and not host.knowledge_service.job_manager._queue.qsize()
                and not any(not task.done() for task in tasks)
                and not (host.recording_store.active and host.recording_store.active.metadata.get('status') == 'active')
            )

        schedule_idle_reclaim(is_idle, lambda: host.recording_store._read_cache.clear())

    def require_backup_idle():
        tasks = [
            *host.background_summary_tasks.values(),
            *host.background_ai_tasks.values(),
            *host.finalization_tasks.values(),
            *host.pdf_ai_background_tasks.values(),
            *host.recording_discard.tasks.values(),
            *host.course_file_api.tasks.values(),
            *host.upload_jobs.tasks.values(),
            *host.intelligence_router.intelligence_service._running_tasks.values(),
            *host.intelligence_router.intelligence_service._debounce_tasks.values(),
            host.smartclass_service.job,
            host.smartclass_service.catalog_job,
        ]
        if (
            host.service_draining
            or host.backup_manager.busy
            or host.drive_backup_manager.busy
            or host.drive_backup_manager.pending_auth
            or host.service_mutations > 1
            or host.model_manager.active_jobs
            or host.model_manager.connected_clients
            or host.running_batch_ids
            or host.record_operations
            or host.classroom_chat_running
            or host.knowledge_service.job_manager._active_job_id
            or host.knowledge_service.job_manager._queue.qsize()
            or host.course_file_api.lock.locked()
            or host.pdf_ai_lock.locked()
            or any(task is not None and not task.done() for task in tasks)
            or any(
                record.metadata.get("status") in {"active", "processing"}
                for record in host.recording_store.list_records()
            )
        ):
            raise HTTPException(409, "录音、课程或后台任务仍在处理，请完成或暂停后再导出日常备份")

    async def service_guard(request: Request, call_next):
        if (
            os.getenv('SONALORE_PREVIEW') == '1'
            and '/ideashell/' in request.url.path
            and request.method not in {'GET', 'HEAD', 'OPTIONS'}
            and request.url.path.rsplit('/', 1)[-1] in {'push', 'pull', 'reconcile'}
        ):
            return JSONResponse(
                {'detail': '这是隔离测试页，外部笔记同步已停用。请使用原来的 http://127.0.0.1:8765/ 正式页面。'},
                status_code=409,
            )
        if not http_request_allowed(
            request,
            os.getenv("SONALORE_ALLOWED_ORIGINS", ""),
            testing=(bool(os.getenv("SONALORE_DATA_DIR")) and os.getenv("SONALORE_PACKAGED") != "1"),
        ):
            return JSONResponse({"detail": "请求来源不受信任，请从本机工作台操作"}, status_code=403)
        if host.service_draining and request.method not in {"GET", "HEAD"} and not request.url.path.startswith("/api/service/"):
            return JSONResponse({"detail": "服务正在安全退出，请重新启动后继续"}, status_code=503)
        if host.backup_manager.busy and request.method not in {"GET", "HEAD", "OPTIONS"}:
            return JSONResponse({"detail": "日常备份正在打包，请完成后再启动任务或修改配置"}, status_code=409)
        target = re.match(r'^/api/recordings/([^/]+)(?:/|$)', request.url.path)
        if target:
            host.recording_discard.reconcile_restored(target.group(1))
        if (
            target
            and request.method not in {'GET', 'HEAD', 'OPTIONS'}
            and not request.url.path.endswith('/discard')
            and host.recording_discard.busy(target.group(1))
        ):
            return JSONResponse({'detail': '这条录音正在安全丢弃，请等待完成'}, status_code=409)
        tracked = request.method not in {"GET", "HEAD", "OPTIONS"} and not request.url.path.startswith("/api/service/")
        if tracked:
            host.service_mutations += 1
        try:
            return await call_next(request)
        finally:
            if tracked:
                host.service_mutations -= 1

    @api_router.get("/api/ai/secrets")
    async def ai_secret_status() -> dict[str, Any]:
        return {"saved": host.ai_secret_store.status(), "storage": "local_user_only"}

    @api_router.get('/api/ai/settings')
    async def get_ai_settings():
        try:
            return {'settings': host.ai_preferences.read(), 'saved': host.ai_secret_store.status()}
        except (OSError, ValueError) as exc:
            raise HTTPException(500, '本机 AI 配置读取失败，未用默认值覆盖') from exc

    @api_router.get('/api/mineru/settings')
    async def get_mineru_settings():
        try:
            return {
                "settings": mineru_settings.read(),
                "defaults": DEFAULT_MINERU_SETTINGS,
                "tier_choices": CHOICES["tier"],
                "runtime": runtime_info(find_mineru_binary()),
            }
        except (OSError, ValueError) as exc:
            raise HTTPException(500, "本机 MinerU 配置读取失败，未用默认值覆盖") from exc

    @api_router.put('/api/mineru/settings')
    async def save_mineru_settings(payload: dict[str, Any] = Body(...)):
        try:
            return {
                "settings": mineru_settings.save(payload.get("settings")),
                "runtime": runtime_info(find_mineru_binary()),
            }
        except (OSError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @api_router.put('/api/ai/settings')
    async def save_ai_settings(payload: dict[str, Any] = Body(...)):
        try:
            settings = host.ai_preferences.save(payload.get('settings'), host.ai_secret_store)
            return {'settings': settings, 'saved': host.ai_secret_store.status()}
        except (OSError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @api_router.delete('/api/ai/settings')
    async def clear_ai_settings():
        host.ai_preferences.clear()
        host.ai_secret_store.clear()
        return {'cleared': True}

    @api_router.put("/api/ai/secrets")
    async def save_ai_secrets(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            return {"saved": host.ai_secret_store.update(payload.get("keys"), payload.get("base_urls"))}
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @api_router.delete("/api/ai/secrets")
    async def clear_ai_secrets() -> dict[str, bool]:
        host.ai_secret_store.clear()
        return {"cleared": True}

    @api_router.post("/api/ai/test")
    async def test_provider(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        config = payload.get("config")
        if not isinstance(config, dict):
            raise HTTPException(status_code=400, detail="AI 配置格式无效")
        mode = str(payload.get("mode") or "sentence")
        required_mode = mode if mode in {"sentence", "review", "summary", "correction", "global"} else "sentence"
        try:
            candidate_ai = config.get("ai") if isinstance(config.get("ai"), dict) else {}
            candidate = candidate_ai if required_mode == "sentence" else candidate_ai.get(required_mode + "_provider")
            if not isinstance(candidate, dict):
                candidate = {}
            api_mode(candidate)
            has_candidate = bool(candidate.get('base_url') and candidate.get('model'))
            if has_candidate:
                config = copy.deepcopy(config)
                config["ai"] = copy.deepcopy(candidate_ai)
                params = candidate.get("extra_params", {})
                if isinstance(params, str):
                    params = json.loads(params)
                if not isinstance(params, dict):
                    raise ValueError(f"{required_mode} AI 参数必须是 JSON 对象")
                from sonalore_app.ai_secrets import endpoint_identity

                endpoint_identity(candidate.get("base_url"))
            else:
                config = host.ai_preferences.task_config(config, required_modes=(required_mode,))
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        try:
            test_timeout = 60
            return await asyncio.wait_for(host.test_ai_connection(config, mode), timeout=test_timeout)
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail=f"{test_timeout} 秒内未完成测试，请检查网络、服务地址或模型响应速度",
            ) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @api_router.post("/api/service/{action}")
    async def service_stop_guard(action: str, request: Request):
        token = os.getenv("SONALORE_INSTANCE")
        if not token or service_header(request.headers, "control") != token:
            raise HTTPException(403, "请使用本机停止服务启动器")
        if action == "cancel-stop":
            host.service_draining = False
            host.library_watch.draining = False
            return {"ready": False}
        if action == "request-stop":
            host.service_draining = True
            host.library_watch.draining = True
            host.smartclass_service.service_draining = True
            await host.smartclass_service.stop()
            host.library_watch.publish()
            return {"ready": True}
        if action != "prepare-stop":
            raise HTTPException(404, "操作不存在")
        active = host.recording_store.active
        tasks = [
            *host.background_summary_tasks.values(),
            *host.background_ai_tasks.values(),
            *host.finalization_tasks.values(),
            *host.recording_discard.tasks.values(),
            *host.pdf_ai_background_tasks.values(),
            *host.course_file_api.tasks.values(),
            *host.upload_jobs.tasks.values(),
            *host.intelligence_router.intelligence_service._running_tasks.values(),
            *host.intelligence_router.intelligence_service._debounce_tasks.values(),
        ]
        if (
            host.backup_manager.busy
            or host.backup_manager.downloads
            or host.drive_backup_manager.busy
            or host.drive_backup_manager.pending_auth
            or host.service_mutations
            or host.model_manager.active_jobs
            or host.model_manager.connected_clients
            or host.running_batch_ids
            or host.record_operations
            or any(item['status'] == 'running' for item in host.ideashell_auto_push.items)
            or host.knowledge_service.job_manager._active_job_id
            or host.knowledge_service.job_manager._queue.qsize()
            or any(not t.done() for t in tasks)
            or (active and active.metadata.get("status") == "active")
        ):
            raise HTTPException(409, "录音或任务仍在运行，进度已保留，请完成或暂停后再停止")
        host.service_draining = True
        host.library_watch.draining = True
        host.library_watch.publish()
        return {"ready": True}

    @api_router.get("/api/health")
    async def health() -> dict[str, Any]:
        from sonalore_app.runtime_memory import last_reclaim, rss_bytes

        worker = host.model_manager.worker
        worker_pid = worker.pid if worker is not None and worker.is_alive() else None
        return {
            "service": "workbench",
            "pid": os.getpid(),
            "instance": os.getenv("SONALORE_INSTANCE", ""),
            "cpu_seconds": time.process_time(),
            "standby": {"mode": "active", "blockers": host.standby_blockers()},
            "status": host.model_manager.status,
            "detail": host.model_manager.detail,
            "device": host.model_manager.device,
            "load_seconds": host.model_manager.load_seconds,
            "performance": host.model_manager.performance(),
            "model": f"Qwen3-ASR-1.7B {host.model_manager.precision} ({host.model_manager.backend.upper()})",
            "model_path": str(host.model_manager.effective_model_path),
            "asr_provider": get_asr_settings().get("provider", "local"),
            "local_model_loaded": worker_pid is not None,
            "asr_worker_pid": worker_pid,
            "idle_release_seconds": host.model_manager.idle_release_seconds,
            "memory": {
                'rss_bytes': rss_bytes(),
                'asr_worker_rss_bytes': rss_bytes(worker_pid) if worker_pid else 0,
                'last_reclaim': dict(last_reclaim),
            },
        }

    @api_router.get("/api/config")
    async def public_config() -> dict[str, Any]:
        saved_keys = host.ai_secret_store.status()
        return {
            "feature_version": "library-upgrade-v15-classroom-chat",
            "knowledge_feature_version": "course-knowledge-v1",
            "preview": os.getenv("SONALORE_PREVIEW") == "1",
            "ai_base_url": os.getenv("AI_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1",
            "ai_model": os.getenv("AI_MODEL", "gpt-5-mini"),
            "ai_review_base_url": os.getenv("AI_REVIEW_BASE_URL") or os.getenv("AI_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1",
            "ai_review_model": os.getenv("AI_REVIEW_MODEL") or os.getenv("AI_MODEL", "gpt-5-mini"),
            "has_review_api_key": bool(saved_keys["review"] or os.getenv("AI_REVIEW_API_KEY") or os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY")),
            "ai_summary_base_url": os.getenv("AI_SUMMARY_BASE_URL") or os.getenv("AI_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1",
            "ai_summary_model": os.getenv("AI_SUMMARY_MODEL") or os.getenv("AI_MODEL", "gpt-5-mini"),
            "has_summary_api_key": bool(saved_keys["summary"] or os.getenv("AI_SUMMARY_API_KEY") or os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY")),
            "default_context_window": DEFAULT_CONTEXT_WINDOW,
            "has_api_key": bool(saved_keys["sentence"] or os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY")),
            "saved_provider_keys": saved_keys,
            "default_asr_params": DEFAULT_ASR_PARAMS,
            "default_live_params": DEFAULT_LIVE_PARAMS,
            "default_ai_system_prompt": DEFAULT_AI_SYSTEM_PROMPT,
            "default_ai_title_prompt": DEFAULT_AI_TITLE_PROMPT,
            "default_note_summary_prompt": DEFAULT_NOTE_SUMMARY_PROMPT,
            "default_note_abstract_prompt": DEFAULT_NOTE_ABSTRACT_PROMPT,
        }

    @api_router.get("/static/notes.html")
    @api_router.get("/notes")
    async def notes_page(request: Request) -> RedirectResponse:
        query = request.url.query
        return RedirectResponse("/course-files" + ("?" + query if query else ""), status_code=307)

    @page_router.get("/workspace")
    async def workspace_page() -> FileResponse:
        return FileResponse(host.ROOT / "static" / "workspace.html", headers={"Cache-Control": "no-store"})

    @page_router.get("/library")
    async def library_page():
        return FileResponse(host.ROOT / "static" / "index.html", headers={"Cache-Control": "no-store"})

    @page_router.get("/tasks")
    async def task_center_page():
        return FileResponse(host.ROOT / "static" / "tasks.html", headers={"Cache-Control": "no-store"})

    @page_router.get("/course-files")
    async def course_files_page() -> FileResponse:
        return FileResponse(host.ROOT / "static" / "course-files.html", headers={"Cache-Control": "no-store"})

    @page_router.get("/")
    async def index() -> FileResponse:
        return FileResponse(
            host.ROOT / "static" / "index.html",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    for name, value in {
        'standby_blockers': standby_blockers,
        'can_enter_standby': can_enter_standby,
        'standby_context': standby_context,
        'restore_standby_context': restore_standby_context,
        'schedule_memory_cleanup': schedule_memory_cleanup,
        'require_backup_idle': require_backup_idle,
        'service_guard': service_guard,
        'ai_secret_status': ai_secret_status,
        'get_ai_settings': get_ai_settings,
        'get_mineru_settings': get_mineru_settings,
        'save_mineru_settings': save_mineru_settings,
        'save_ai_settings': save_ai_settings,
        'clear_ai_settings': clear_ai_settings,
        'save_ai_secrets': save_ai_secrets,
        'clear_ai_secrets': clear_ai_secrets,
        'test_provider': test_provider,
        'service_stop_guard': service_stop_guard,
        'health': health,
        'public_config': public_config,
        'notes_page': notes_page,
        'workspace_page': workspace_page,
        'library_page': library_page,
        'task_center_page': task_center_page,
        'course_files_page': course_files_page,
        'index': index,
    }.items():
        setattr(host, name, value)

    return api_router, page_router
