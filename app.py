"""SonaLore FastAPI application assembly and route mounting."""
from __future__ import annotations

import asyncio
import os
import sys
import time
from contextlib import asynccontextmanager, contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

from sonalore_app import ideashell_edit_push, smartclass_service
from sonalore_app.ai import (
    close_ai_clients,
    generate_recording_title,
    polish_and_translate,
    polish_timestamped_segments,
    polish_timestamped_segments_resilient,
    summarize_transcript,
    test_ai_connection,
)
from sonalore_app.ai_preferences import ai_preferences
from sonalore_app.ai_secrets import ai_secret_store
from sonalore_app.asr_providers import asr_settings_router, get_asr_settings
from sonalore_app.audio import (
    convert_audio_to_aac,
    decode_audio_file,
    split_audio_to_aac,
    split_audio_to_aac_lossless,
    vad_split_ranges,
)
from sonalore_app.batch_ai import (
    build_note_summary,
    correct_batch_segment,
    global_rewrite_events,
    regenerate_note_abstract,
    segment_ai_complete,
)
from sonalore_app.batch_pipeline import SegmentCorrectionPipeline
from sonalore_app.categories import change_category
from sonalore_app.chapter_routes import chapter_router
from sonalore_app.classroom_chat import classroom_chat_router
from sonalore_app.classroom_intelligence.routes import classroom_intelligence_router
from sonalore_app.classroom_intelligence.service import configure_intelligence
from sonalore_app.course_file_routes import CourseFileAPI
from sonalore_app.course_files import CourseFiles
from sonalore_app.course_stream import CourseStreamManager, course_stream_router
from sonalore_app.courseware_publish import sharingnotes_state
from sonalore_app.drive_backup import DriveBackup, drive_backup_router
from sonalore_app.environment import adopt_legacy_environment
from sonalore_app.homework import homework_router
from sonalore_app.ideashell_auto_push import AutoPushQueue, PermanentPushError
from sonalore_app.ideashell_sync import ideashell_manager
from sonalore_app.knowledge.config_routes import knowledge_config_router
from sonalore_app.knowledge.coordinator import KnowledgeCoordinator
from sonalore_app.knowledge.routes import knowledge_router
from sonalore_app.knowledge.service import KnowledgeService
from sonalore_app.knowledge.task_adapter import IntelligenceTasks
from sonalore_app.lazy import lazy_module
from sonalore_app.library_backup import BackupManager, backup_router, backup_sources
from sonalore_app.live_session import TranscriptionSession
from sonalore_app.local_reader import local_reader_router
from sonalore_app.mineru_settings import mineru_settings
from sonalore_app.model_runtime import ModelManager
from sonalore_app.note_library import NoteLibrary, note_library_router
from sonalore_app.note_routes import note_router
from sonalore_app.paths import PRIVATE_ROOT
from sonalore_app.pdf_ai import find_mineru_binary
from sonalore_app.pdf_jobs import PDFJobs
from sonalore_app.platform_support import register_web_mime_types
from sonalore_app.recording_discard import RecordingDiscard
from sonalore_app.recovery_api import recovery_router
from sonalore_app.routes import (
    register_ai_task_routes,
    register_ideashell_routes,
    register_library_routes,
    register_live_ws_routes,
    register_recording_routes,
    register_settings_service,
    register_summary_routes,
)
from sonalore_app.context_budget import estimate_tokens
from sonalore_app.section_page_routes import section_page_router
from sonalore_app.settings import (
    DEFAULT_AI_TITLE_PROMPT,
    DEFAULT_NOTE_ABSTRACT_PROMPT,
    DEFAULT_NOTE_SUMMARY_PROMPT,
)
from sonalore_app.shared_library import LibraryWatch, discover_courses
from sonalore_app.sharingnotes_courseware import CoursewareSource
from sonalore_app.sharingnotes_publish import AutoPublisher
from sonalore_app.storage import RecordingRecord, app_settings, recording_store
from sonalore_app.task_center import task_center_router
from sonalore_app.transcription_assist.routes import transcription_assist_router
from sonalore_app.transcription_assist.service import configure_knowledge
from sonalore_app.upload_jobs import UploadJobs
from sonalore_app.upload_routes import upload_router
from sonalore_app.yuketang.routes import yuketang_router
from sonalore_app.yuketang.service import YuketangService

np = lazy_module("numpy")

ROOT = Path(__file__).resolve().parent
if not os.getenv("SONALORE_DATA_DIR"):
    load_dotenv(ROOT / ".env")
    adopt_legacy_environment()

from sonalore_app.model_setup import model_path

MODEL_PATH = model_path()
model_manager = ModelManager(MODEL_PATH)

SUMMARY_WORKFLOW_TIMEOUT_SECONDS = 7200
SUMMARY_SMALL_OPERATION_TIMEOUT_SECONDS = 1800
SUMMARY_QUEUE_CONCURRENCY = max(1, min(12, int(os.getenv("SONALORE_SUMMARY_CONCURRENCY") or 6)))
_summary_queue_semaphore: asyncio.Semaphore | None = None
_summary_queue_loop = None
summary_queue_order: list[str] = []

service_draining = False
service_mutations = 0


@asynccontextmanager
async def lifespan(_: FastAPI):
    with recording_store.service_startup():
        await asyncio.to_thread(review_library._archive_lesson_pdfs)
        async with smartclass_service.lifespan(smartclass_service.app):
            await library_watch.start()
            course_file_api.auto.schedule_scan()
            await sharingnotes_publisher.start()
            yuketang_service.loop = asyncio.get_running_loop()
            from sonalore_app.standby_state import restore_deadlines

            restore_deadlines(drive_backup_manager)
            await drive_backup_manager.start_loop()
            await knowledge_service.start()
            await knowledge_coordinator.start()
            intelligence_service = getattr(intelligence_router, "intelligence_service", None)
            if intelligence_service and hasattr(intelligence_service, "start"):
                await intelligence_service.start()
            from sonalore_app.remote_backlog import recovery_loop

            backlog = asyncio.create_task(
                recovery_loop(
                    recording_store,
                    model_manager,
                    live_sessions,
                    lambda ident: ident in record_operations
                    or ident in finalization_tasks
                    or ident in running_batch_ids
                    or recording_discard.busy(ident),
                    claim=backlog_record_claim,
                    on_completed=backlog_completed,
                    on_idle=schedule_memory_cleanup,
                )
            )
            correction_recovery = asyncio.create_task(resume_correction_verifications())
            from sonalore_app.auto_resume import AutoResume, realtime_lease_active

            auto_resume = asyncio.create_task(
                AutoResume(
                    lambda: task_center.snapshot(),
                    lambda p, t: task_center.perform(p, t),
                    lambda: bool(
                        live_sessions
                        or record_operations
                        or model_manager.active_jobs
                        or realtime_lease_active()
                        or (recording_store.active and recording_store.active.metadata.get("status") == "active")
                    ),
                ).run()
            )
            if os.getenv("SONALORE_PREVIEW") != "1":
                await ideashell_auto_push.start()
            try:
                yield
            finally:
                await ideashell_auto_push.close()
                await drive_backup_manager.close()
                backlog.cancel()
                correction_recovery.cancel()
                auto_resume.cancel()
                await asyncio.gather(backlog, correction_recovery, auto_resume, return_exceptions=True)
                await recording_discard.close()
                intelligence_service = getattr(intelligence_router, "intelligence_service", None)
                if intelligence_service and hasattr(intelligence_service, "close"):
                    await intelligence_service.close()
                await knowledge_coordinator.close()
                await knowledge_service.close()
                from sonalore_app.knowledge.embeddings import close_embedder

                await asyncio.to_thread(close_embedder)
                await backup_manager.close()
                await sharingnotes_publisher.close()
                await local_sharingnotes.close()
                await library_watch.close()
                await course_stream_manager.close()
                tasks = [
                    *background_summary_tasks.values(),
                    *background_ai_tasks.values(),
                    *finalization_tasks.values(),
                    *pdf_ai_background_tasks.values(),
                    *course_file_api.tasks.values(),
                    *upload_jobs.tasks.values(),
                ]
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                await model_manager.close()
                await close_ai_clients()


register_web_mime_types()
app = FastAPI(title="Qwen3-ASR 本地语音工作台", lifespan=lifespan)

record_operations: set[str] = set()
summary_jobs: dict[str, dict[str, Any]] = {}
background_summary_tasks: dict[str, asyncio.Task[Any]] = {}
background_ai_tasks: dict[str, asyncio.Task[Any]] = {}
background_ai_records: dict[str, RecordingRecord] = {}
finalization_tasks: dict[str, asyncio.Task[Any]] = {}
live_sessions: dict[str, TranscriptionSession] = {}
classroom_chat_running: set[str] = set()
segment_retry_locks: dict[tuple[str, int], asyncio.Lock] = {}
pause_requested_tasks: set[str] = set()
cancel_requested_tasks: set[str] = set()
running_batch_ids: set[str] = set()

pdf_ai_lock = asyncio.Lock()
pdf_jobs = PDFJobs(pdf_ai_lock)
pdf_ai_jobs = pdf_jobs.jobs
pdf_ai_background_tasks = pdf_jobs.tasks


def submit_vga_note(record, asset_id, spec):
    start_summary_job(
        record,
        {
            "config": spec.note_config
            or {
                "title": record.metadata.get("title", ""),
                "category": record.metadata.get("category", "未分类"),
            },
            "material_coverage": "selected_files",
            "_preserve_review_materials": True,
        },
        automatic=True,
    )


def recording_is_busy(session_id: str, *, owner: asyncio.Task[Any] | None = None) -> bool:
    discard = globals().get("recording_discard")
    if discard and discard.busy(session_id):
        return True
    if session_id in record_operations or session_id in running_batch_ids or session_id in classroom_chat_running:
        return True
    uploads = globals().get("upload_jobs")
    if uploads and any(
        job.get("recording_id") == session_id and ident in uploads.tasks and uploads.tasks[ident] is not owner
        for ident, job in uploads.jobs.items()
    ):
        return True
    tasks = [background_summary_tasks.get(session_id), finalization_tasks.get(session_id)]
    tasks.extend(task for key, task in background_ai_tasks.items() if key.endswith(":" + session_id))
    return any(task is not None and task is not owner and not task.done() for task in tasks)


def require_recording_available(session_id: str, *, owner: asyncio.Task[Any] | None = None) -> None:
    if recording_is_busy(session_id, owner=owner):
        raise HTTPException(
            status_code=409,
            detail="这条录音正在处理，请完成后再操作",
            headers={"Retry-After": "3"},
        )


@contextmanager
def backlog_record_claim(session_id):
    require_recording_available(session_id, owner=asyncio.current_task())
    record_operations.add(session_id)
    try:
        yield
    finally:
        record_operations.discard(session_id)


def backlog_completed(session_id):
    record = recording_store.find(session_id)
    if record is None or record.metadata.get("status") != "completed":
        return
    intent = record.metadata.get("summary_job") or {}
    if intent.get("status") == "queued" and intent.get("automatic") and not intent.get("cancel_requested"):
        start_summary_job(record, {"config": ai_preferences.task_config()}, automatic=True)


def recording_operation(function):
    @wraps(function)
    async def guarded(session_id: str, *args, **kwargs):
        require_recording_available(session_id, owner=asyncio.current_task())
        record_operations.add(session_id)
        is_summary = function.__name__ in {"generate_library_summary", "generate_library_summary_abstract"}
        timeout_seconds = (
            SUMMARY_WORKFLOW_TIMEOUT_SECONDS
            if function.__name__ == "generate_library_summary"
            else SUMMARY_SMALL_OPERATION_TIMEOUT_SECONDS
        )
        if is_summary:
            summary_jobs[session_id] = {
                "task": asyncio.current_task(),
                "started": time.monotonic(),
                "timeout_seconds": timeout_seconds,
            }
        try:
            if is_summary:
                return await asyncio.wait_for(function(session_id, *args, **kwargs), timeout=timeout_seconds)
            return await function(session_id, *args, **kwargs)
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail=f"本次处理达到 {timeout_seconds // 60:g} 分钟总时限，已保存检查点；继续会复用已完成内容",
            ) from exc
        except asyncio.CancelledError:
            if background_summary_tasks.get(session_id) is asyncio.current_task():
                raise
            if is_summary:
                raise HTTPException(status_code=409, detail="已取消总结生成，已完成分块保留，下次可继续")
            raise
        finally:
            if is_summary:
                summary_jobs.pop(session_id, None)
            record_operations.discard(session_id)
            schedule_memory_cleanup()

    return guarded


def _remember_ai_keys(config: Any) -> None:
    if os.getenv("SONALORE_TESTING") == "1":
        if isinstance(config, dict):
            from sonalore_app.ai import provider_for_mode

            ai = config.get("ai") if isinstance(config.get("ai"), dict) else {}
            values = {
                mode: str((ai.get(mode + "_provider") or {}).get("api_key") or "")
                for mode in ("sentence", "review", "summary", "correction", "global")
            }
            if any(values.values()):
                ai_secret_store.update(values, {mode: provider_for_mode(ai, mode).get("base_url") for mode in values})
        return
    return


def _saved_ai_task_config(record: RecordingRecord, kind: str) -> dict[str, Any]:
    """Build task configuration only from the server-side saved AI settings."""
    required_mode = {"refinement": "correction", "live_summary": "review", "summary": "summary"}.get(kind, "correction")
    course = record.metadata.get("course_settings") or {}
    config = ai_preferences.task_config({}, course=course, required_modes=(required_mode,))
    if kind == "refinement":
        config.update(ai_correction=True, translation="off")
    elif kind == "live_summary":
        config.update(summary_enabled=True)
    elif kind == "summary":
        config["_note_summary_system_prompt"] = config.get("_note_summary_system_prompt") or DEFAULT_NOTE_SUMMARY_PROMPT
        config["_note_abstract_system_prompt"] = (
            config.get("_note_abstract_system_prompt") or DEFAULT_NOTE_ABSTRACT_PROMPT
        )
    return config


# Core services and sub-routers
course_file_api = CourseFileAPI(
    app_settings, recording_store, ideashell_manager, pdf_ai_lock, note_callback=submit_vga_note
)
course_file_api.auto.busy = lambda: bool(
    {"recording", "recording_operation", "batch", "classroom_chat", "inference", "pdf"} & set(standby_blockers())
)
library_watch = LibraryWatch(app_settings, recording_store)
library_watch.on_change = lambda: course_file_api.auto.schedule_scan()
sharingnotes_publisher = AutoPublisher(
    recording_store, courseware=CoursewareSource(CourseFiles(app_settings)), startup_delay=3, questions=app_settings
)
backup_manager = BackupManager()

app.include_router(course_file_api.router)
app.include_router(homework_router(app_settings, course_file_api.guard, course_file_api.lock, sharingnotes_publisher.question_state))

knowledge_service = KnowledgeService(app_settings, recording_store, course_file_api.store)
configure_knowledge(knowledge_service)
knowledge_coordinator = KnowledgeCoordinator(knowledge_service)
app.include_router(knowledge_router(knowledge_service))
app.include_router(knowledge_config_router(knowledge_service))

app.include_router(asr_settings_router(model_manager))
app.include_router(
    transcription_assist_router(recording_store, require_available=lambda ident: require_recording_available(ident))
)

intelligence_router = classroom_intelligence_router(
    recording_store, knowledge_service, ai_preferences, ai_secret_store, live_sessions
)
app.include_router(intelligence_router)
configure_intelligence(intelligence_router.intelligence_service)

app.include_router(
    classroom_chat_router(
        recording_store, ai_preferences, ai_secret_store, live_sessions, classroom_chat_running, knowledge_service
    )
)

yuketang_service = YuketangService()
smartclass_service.import_completed_hooks.append(
    lambda entry: yuketang_service.auto_sync.on_import_completed(entry.get("category"))
)
app.include_router(yuketang_router(yuketang_service, course_file_api.guard, lambda: list(app_settings.categories)))

# Register domain route modules extracted from app.py
_host = sys.modules[__name__]
_settings_api_router, _page_router = register_settings_service(_host)
app.middleware("http")(service_guard)

_summary_router = register_summary_routes(_host)
_ai_task_router = register_ai_task_routes(_host)
_library_router = register_library_routes(_host)
_ideashell_router = register_ideashell_routes(_host)
_recording_router = register_recording_routes(_host)
_live_ws_router = register_live_ws_routes(_host)

# Dependent managers wired to extracted callbacks
ideashell_auto_push = AutoPushQueue(
    PRIVATE_ROOT / "ideashell-auto-push.json",
    recording_store.find,
    recording_is_busy,
    auto_push_generated_note,
)
recording_discard = RecordingDiscard(recording_store, live_sessions, _quiesce_discarded_recording)
course_stream_manager = CourseStreamManager(
    model_manager,
    recording_store,
    app_settings,
    running_batch_ids,
    is_record_busy=recording_is_busy,
    prepare_resume=prepare_course_resume,
)
upload_jobs = UploadJobs(
    batch_transcription_stream,
    recording_store.find,
    redacted_batch_config,
    _remember_ai_keys,
    require_available=require_recording_available,
)

# Mount extracted domain routers directly onto app.router.routes so APIRoute
# introspection and route ordering (e.g. /static/notes.html & /notes ahead of /static)
# match direct @app.<method> registrations.
for _domain_router in (
    _settings_api_router,
    _summary_router,
    _ai_task_router,
    _library_router,
    _ideashell_router,
):
    app.router.routes.extend(_domain_router.routes)
app.include_router(ideashell_edit_push.edit_push_router(ideashell_auto_push))
app.router.routes.extend(_recording_router.routes)
app.include_router(course_stream_router(course_stream_manager))
app.include_router(upload_router(upload_jobs, recording_store, require_recording_available))
app.router.routes.extend(_live_ws_router.routes)

app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

intelligence_tasks = IntelligenceTasks(knowledge_service, intelligence_router.intelligence_service, recording_store)
task_center = task_center_router(
    compact_ai_tasks, ai_task_action, course_file_api, pdf_jobs, upload_jobs, intelligence_tasks
)
app.include_router(task_center)

app.include_router(note_router(recording_store, recording_operation))
reader_router, local_sharingnotes = local_reader_router(
    recording_store,
    ROOT / "sharingnotes_local",
    PRIVATE_ROOT / "sharingnotes-local",
    CourseFiles(app_settings),
    app_settings,
)
app.include_router(reader_router)
app.include_router(section_page_router(recording_store, course_file_api))
app.include_router(chapter_router(recording_store, recording_operation))
review_library = NoteLibrary(app_settings, recording_store)
app.include_router(note_library_router(app_settings, recording_store, library=review_library))
drive_backup_manager = DriveBackup(
    app_settings,
    recording_store,
    review_library,
    can_run=lambda: not backup_manager.busy and not service_draining,
)
app.include_router(drive_backup_router(drive_backup_manager))

app.include_router(recovery_router(backup_manager, app_settings, require_backup_idle))
app.include_router(
    backup_router(
        backup_manager,
        lambda: backup_sources(app_settings, recording_store, review_library),
        require_backup_idle,
    )
)

smartclass_service.app.state.recording_store = recording_store
smartclass_service.app.state.course_file_api = course_file_api
smartclass_service.app.state.course_stream_manager = course_stream_manager
app.mount("/course", smartclass_service.app)

app.router.routes.extend(_page_router.routes)
