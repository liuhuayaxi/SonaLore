"""AI task center, refinement, live summary, and task action routes."""
from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from sonalore_app.ai import (
    AIRequestError,
    api_rewrite_source_budget,
    concurrency_for,
    context_window_for,
    is_recoverable_structured_error,
    uses_api_gemini_correction,
    uses_long_context_gemini,
)
from sonalore_app.ai_activity import task_ai_activity, track_ai_activity
from sonalore_app.context_budget import chunk_text_blocks, estimate_tokens
from sonalore_app.note_content import transcript_blocks
from sonalore_app.review import due_summary_windows
from sonalore_app.settings import DEFAULT_NOTE_ABSTRACT_PROMPT, DEFAULT_NOTE_SUMMARY_PROMPT
from sonalore_app.storage import RecordingRecord, format_clock, local_now

AI_TASK_LABELS = {
    "summary": "课后复习笔记",
    "refinement": "转写校对",
    "live_summary": "课堂实时提纲",
}

_BUSY_STATUS_KEEP = {"waiting_retry", "paused", "cancelled", "interrupted", "failed"}

_EMPTY_SPEECH_RE = re.compile(
    r"[\s，。！？,.!?、]*(?:(?:[啊哎诶嗯呃额唔][\s，。！？,.!?、]*)+|(?:那个|就是说)[\s，。！？,.!?、]*)"
)
REFINEMENT_MAX_REQUEST_SECONDS = 420


def _saved_ai_job(record: RecordingRecord, kind: str) -> dict[str, Any]:
    jobs = record.metadata.setdefault("ai_jobs", {})
    if not isinstance(jobs, dict):
        jobs = {}
        record.metadata["ai_jobs"] = jobs
    job = jobs.setdefault(kind, {})
    if not isinstance(job, dict):
        job = {}
        jobs[kind] = job
    return job


def _update_ai_job(record: RecordingRecord, kind: str, **values: Any) -> None:
    job = _saved_ai_job(record, kind)
    if values.get("status") in {"queued", "running", "waiting_retry"}:
        job.pop("task_hidden", None)
    job.update(values, updated_at=local_now())
    record.save_metadata()


def _deduplicated_live_summaries(record: RecordingRecord) -> tuple[list[dict[str, Any]], dict[int, int]]:
    by_end: dict[int, dict[str, Any]] = {}
    attempts: dict[int, int] = {}
    for raw in record.metadata.get("ai_summaries") or []:
        if not isinstance(raw, dict):
            continue
        end = int(round(float(raw.get("end", 0))))
        attempts[end] = attempts.get(end, 0) + 1
        previous = by_end.get(end)
        if previous is None or (previous.get("ai_error") and not raw.get("ai_error")):
            by_end[end] = dict(raw)
        elif previous.get("ai_error") and raw.get("ai_error"):
            by_end[end] = dict(raw)
    return [by_end[key] for key in sorted(by_end)], attempts


def _unique_errors(*values: object) -> str:
    seen: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.append(text)
    return "；".join(seen)


def _first_error(*values: object) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _displayed_ai_status(saved_status: str, running: bool, fallback: str) -> str:
    """A live worker does not hide a terminal pause, cancel, interrupt, or failure."""
    if running and saved_status not in _BUSY_STATUS_KEEP:
        return "running"
    return saved_status or fallback


def _unrefined_segments(record: RecordingRecord) -> list[dict[str, Any]]:
    from sonalore_app.refinement import pending_ids

    ids = pending_ids(record)
    return [segment for segment in record.segments if int(segment.get("id", 0)) in ids]


def _live_summary_interval(record: RecordingRecord, config: dict[str, Any]) -> int:
    try:
        configured = int(config.get("summary_interval_minutes") or 0) * 60
    except (TypeError, ValueError):
        configured = 0
    if configured >= 60:
        return configured
    durations = [
        int(round(float(item.get("end", 0)) - float(item.get("start", 0))))
        for item in record.metadata.get("ai_summaries") or []
        if isinstance(item, dict) and float(item.get("end", 0)) > float(item.get("start", 0))
    ]
    return max(60, min(durations or [600]))


def register_ai_task_routes(host) -> APIRouter:
    router = APIRouter()
    _idle_ai_task_cache: dict[bool, Any] = {}

    def _kind_for(error: str, saved_kind: object, use_saved: bool) -> str:
        if not str(error or "").strip():
            return ""
        kind = str(saved_kind or "").strip()
        if use_saved and kind:
            return kind
        return host._task_error_kind(error)

    def _task_error_view(
        *,
        saved_status: str,
        running: bool,
        job_error: object,
        job_kind: object,
        stream_error: object = "",
        historical_error: object = "",
        historical_kind: object = "",
    ) -> tuple[str, str, str]:
        job_text = str(job_error or "").strip()
        stream_text = str(stream_error or "").strip()
        historical_text = str(historical_error or "").strip()
        if saved_status in {"paused", "cancelled", "interrupted"}:
            previous = _unique_errors(
                *[item for item in (stream_text, historical_text) if item and item != job_text]
            )
            return job_text, previous, _kind_for(job_text, job_kind, True)
        live_attempt = running and saved_status not in _BUSY_STATUS_KEEP
        if live_attempt:
            return "", _unique_errors(job_text, stream_text, historical_text), ""
        if saved_status == "waiting_retry":
            previous = _unique_errors(
                *[item for item in (stream_text, historical_text) if item and item != job_text]
            )
            return job_text, previous, _kind_for(job_text, job_kind, True)
        if saved_status == "completed" and not job_text:
            return historical_text, "", _kind_for(historical_text, historical_kind, bool(historical_text))
        current = _first_error(job_text, stream_text, historical_text)
        if current and current == job_text:
            kind = _kind_for(current, job_kind, True)
        elif current and current == historical_text and not job_text and not stream_text:
            kind = _kind_for(current, historical_kind, True)
        else:
            kind = _kind_for(current, "", False)
        return current, "", kind

    def _summary_error_view(summary: dict[str, Any], status: str) -> tuple[str, str, str]:
        current = str(summary.get("error") or "").strip()
        prior = str(summary.get("previous_error") or "").strip()
        if status in {"queued", "running"}:
            shown, previous = "", _unique_errors(current, prior)
        else:
            shown, previous = current, prior if prior and prior != current else ""
        if not shown:
            return shown, previous, ""
        inferred = host._task_error_kind(shown)
        kind = inferred if inferred != "upstream" else str(summary.get("error_kind") or "upstream")
        return shown, previous, kind

    def _build_compact_ai_tasks(include_history: bool = False) -> list[dict[str, Any]]:
        tasks: list[dict[str, Any]] = []
        try:
            saved_preferences = host.ai_preferences.read()
            saved_providers = saved_preferences.get("function_providers") or {}
        except (OSError, ValueError):
            saved_providers = {}

        def ai_provider_snapshot(kind: str) -> dict[str, Any]:
            mode = {"summary": "summary", "refinement": "correction", "live_summary": "review"}.get(kind, "sentence")
            provider = saved_providers.get(mode) if isinstance(saved_providers, dict) else {}
            provider = provider if isinstance(provider, dict) else {}
            transport = str(provider.get("transport") or "api")
            return {
                "configured_ai_transport": transport,
                "configured_ai_model": str(provider.get("model") or ""),
                "configured_ai_effort": (
                    str(provider.get("extra_params", {}).get("reasoning_effort") or "")
                    if isinstance(provider.get("extra_params"), dict)
                    else ""
                ),
            }

        for record in getattr(host.recording_store, "iter_records", host.recording_store.list_records)():
            base = {
                "recording_id": record.id,
                "recording_title": str(record.metadata.get("title") or "未命名录音"),
                "category": str(record.metadata.get("category") or "未分类"),
            }
            pending = record.metadata.get("pending_segments") or {}
            remote_pending = [
                p
                for p in pending.values()
                if (p.get("config_snapshot") or {}).get("inference_settings", {}).get("asr_provider")
                in {"remote_only", "remote_preferred"}
            ]
            if remote_pending:
                backlog = record.metadata.get("remote_backlog") or {}
                status = backlog.get("status", "pending")
                tasks.append(
                    {
                        **base,
                        "id": f"remote_asr:{record.id}",
                        "type": "remote_asr",
                        "status": status,
                        "phase": backlog.get("message", "录音已保存，等待在本机补转"),
                        "total": len(remote_pending),
                        "completed": 0,
                        "configured_provider": "local",
                        "actual_provider": "local",
                        "actions": ["continue", "cancel"] if status in {"paused", "cancelled"} else ["pause", "cancel"],
                        "updated_at": record.metadata.get("updated_at"),
                    }
                )
            summary = record.metadata.get("summary_job") or {}
            if isinstance(summary, dict) and summary.get("status") in {
                "queued",
                "running",
                "waiting_retry",
                "paused",
                "failed",
                "interrupted",
                "completed_with_errors",
            }:
                draft = record.metadata.get("ai_note_summary_draft") or {}
                summary_progress = host._summary_phase_progress(record, draft)
                status = str(summary.get("status"))
                abstract_pending = host._summary_abstract_pending(record)
                if abstract_pending and status in {"failed", "interrupted"}:
                    status = "completed_with_errors"
                summary_error, summary_previous, summary_kind = _summary_error_view(summary, status)
                tasks.append(
                    {
                        **base,
                        **ai_provider_snapshot("summary"),
                        "id": f"summary:{record.id}",
                        "type": "summary",
                        "label": AI_TASK_LABELS["summary"],
                        "status": status,
                        "error": summary_error,
                        "error_kind": summary_kind,
                        "previous_error": summary_previous,
                        "completed": summary_progress["completed_parts"],
                        "total": int(summary_progress["total_parts"] or 0),
                        "progress_unit": summary_progress.get("unit", "批"),
                        "phase": (
                            "音频与转写已归档，等待本课校对；其他课程继续处理"
                            if status == "queued" and summary.get("waiting_for") == "correction"
                            else f"排队中 · 第 {host.summary_queue_position(record.id)} 位，前面的笔记完成后自动开始"
                            if status == "queued" and host.summary_queue_position(record.id)
                            else "详细笔记已保存 · 短摘要待补齐"
                            if abstract_pending and status == "completed_with_errors"
                            else "录音库短摘要"
                            if abstract_pending
                            else summary_progress["phase"]
                        ),
                        "queue_position": host.summary_queue_position(record.id),
                        "ai_activity": task_ai_activity(f"summary:{record.id}"),
                        "resume_stage": "abstract" if abstract_pending else "",
                        "figures_pending": bool(summary.get("figures_pending")),
                        "figures_pending_reason": str(summary.get("figures_pending_reason") or ""),
                        "retry_in_seconds": int(summary.get("retry_in_seconds") or 0),
                        "auto_retry_count": int(summary.get("auto_retry_count") or 0),
                        "actions": (
                            ["pause", "cancel"]
                            if status in {"queued", "running", "waiting_retry"}
                            else ["continue", "retry", "regenerate", "cancel"]
                        ),
                        "updated_at": str(summary.get("updated_at") or summary.get("started_at") or ""),
                    }
                )

            refinement_job = _saved_ai_job(record, "refinement")
            missing_blocks = [block for block in transcript_blocks(record) if not block["refined"]]
            review_blocks = sum(bool(block.get("correction_review")) for block in missing_blocks)
            unprocessed_blocks = len(missing_blocks) - review_blocks
            from sonalore_app.refinement import saved_progress

            refinement_progress = saved_progress(record)
            refinement_running = f"refinement:{record.id}" in host.background_ai_tasks
            stream_job = getattr(host, "course_stream_manager", None)
            stream_job = stream_job.jobs.get(record.id) if stream_job else None
            if stream_job and stream_job.task and not stream_job.task.done() and stream_job.pipeline:
                refinement_running = True
            live_session = host.live_sessions.get(record.id)
            if live_session and (
                live_session.periodic_tasks.get("review") and not live_session.periodic_tasks["review"].done()
            ):
                refinement_running = True
            refinement_ready = record.metadata.get("status") not in {"active", "processing"}
            if (
                refinement_running
                or refinement_job.get("status")
                in {"queued", "running", "waiting_retry", "paused", "failed", "interrupted", "cancelled"}
                or (refinement_ready and missing_blocks)
            ):
                failed_errors = [
                    str(item.get("ai_error"))
                    for item in [*record.segments, *(record.metadata.get("ai_reviews") or [])]
                    if isinstance(item, dict) and item.get("ai_error")
                ]
                saved_status = str(refinement_job.get("status") or "")
                status = _displayed_ai_status(
                    saved_status,
                    refinement_running,
                    "failed" if failed_errors else "pending",
                )
                if status == "completed" and missing_blocks:
                    status = "pending"
                if review_blocks and not unprocessed_blocks and not refinement_running and status in {"completed", "pending"}:
                    status = "pending"
                if status != "completed":
                    historical_error = failed_errors[-1] if failed_errors else ""
                    stream_error = (record.metadata.get("course_stream") or {}).get("correction_error") or ""
                    attempt_running = refinement_running or bool(stream_job and stream_job.pipeline)
                    task_error, previous_error, error_kind = _task_error_view(
                        saved_status=saved_status,
                        running=attempt_running,
                        job_error=refinement_job.get("error"),
                        job_kind=refinement_job.get("error_kind"),
                        stream_error=stream_error,
                        historical_error=historical_error,
                    )
                    if review_blocks and not unprocessed_blocks and not refinement_running and status == "pending":
                        task_error, error_kind, previous_error = "", "", ""
                    review_only = bool(
                        review_blocks
                        and not unprocessed_blocks
                        and not task_error
                        and not refinement_running
                        and status == "pending"
                    )
                    tasks.append(
                        {
                            **base,
                            **ai_provider_snapshot("refinement"),
                            "id": f"refinement:{record.id}",
                            "type": "refinement",
                            "label": "AI 自动复核" if review_only else AI_TASK_LABELS["refinement"],
                            "status": status,
                            "error": task_error,
                            "error_kind": error_kind,
                            "previous_error": previous_error,
                            "ai_activity": task_ai_activity(f"refinement:{record.id}"),
                            "completed": refinement_progress["saved_segments"],
                            "total": refinement_progress["total_segments"],
                            "progress_unit": "段",
                            "saved_segments": refinement_progress["saved_segments"],
                            "verification": record.metadata.get("correction_verification", {}),
                            "remaining_segments": refinement_progress["remaining_segments"],
                            "total_batches": int(refinement_job.get("total_batches") or 0),
                            "completed_batches": int(refinement_job.get("completed_batches") or 0),
                            "missing_blocks": len(missing_blocks),
                            "review_required_blocks": review_blocks,
                            "unprocessed_blocks": unprocessed_blocks,
                            "attention_kind": "auto_review" if review_only else "error" if task_error else "pending",
                            "phase": (
                                f"AI 自动复核 · {review_blocks} 段改动待检查"
                                if review_only
                                else str(refinement_job.get("phase") or "")
                            ),
                            "retry_in_seconds": int(refinement_job.get("retry_in_seconds") or 0),
                            "auto_retry_count": int(refinement_job.get("auto_retry_count") or 0),
                            "actions": (
                                ["pause", "cancel"]
                                if status in {"queued", "running", "waiting_retry"}
                                else ["continue", "retry", "cancel"]
                            ),
                            "updated_at": str(refinement_job.get("updated_at") or record.metadata.get("updated_at") or ""),
                        }
                    )

            summaries, attempts = _deduplicated_live_summaries(record)
            failed = next((item for item in summaries if item.get("ai_error")), None)
            live_job = _saved_ai_job(record, "live_summary")
            live_running = f"live_summary:{record.id}" in host.background_ai_tasks
            live_session = host.live_sessions.get(record.id)
            if live_session and (
                live_session.periodic_tasks.get("summary") and not live_session.periodic_tasks["summary"].done()
            ):
                live_running = True
            live_cancelled = live_job.get("status") == "cancelled" and not live_running
            if not live_cancelled and (
                failed
                or live_running
                or live_job.get("status") in {"queued", "running", "waiting_retry", "paused", "failed", "interrupted"}
            ):
                saved_status = str(live_job.get("status") or "")
                status = _displayed_ai_status(saved_status, live_running, "failed")
                if status != "completed":
                    historical_error = str((failed or {}).get("ai_error") or "")
                    error, previous_error, error_kind = _task_error_view(
                        saved_status=saved_status,
                        running=live_running,
                        job_error=live_job.get("error"),
                        job_kind=live_job.get("error_kind"),
                        historical_error=historical_error,
                        historical_kind=(failed or {}).get("error_kind"),
                    )
                    failed_end = int(round(float((failed or {}).get("end", 0))))
                    tasks.append(
                        {
                            **base,
                            **ai_provider_snapshot("live_summary"),
                            "id": f"live_summary:{record.id}",
                            "type": "live_summary",
                            "label": AI_TASK_LABELS["live_summary"],
                            "status": status,
                            "error": error,
                            "previous_error": previous_error,
                            "ai_activity": task_ai_activity(f"live_summary:{record.id}"),
                            "error_kind": error_kind,
                            "completed": int(
                                live_job.get("completed")
                                or len([item for item in summaries if item.get("summary") and not item.get("ai_error")])
                            ),
                            "total": int(live_job.get("total") or len(summaries)),
                            "range_start": float((failed or {}).get("start", 0)),
                            "range_end": float((failed or {}).get("end", 0)),
                            "attempts": attempts.get(failed_end, 0),
                            "retry_in_seconds": int(live_job.get("retry_in_seconds") or 0),
                            "auto_retry_count": int(live_job.get("auto_retry_count") or 0),
                            "actions": (
                                ["pause", "cancel"]
                                if status in {"queued", "running", "waiting_retry"}
                                else ["continue", "retry", "cancel"]
                            ),
                            "updated_at": str(live_job.get("updated_at") or record.metadata.get("updated_at") or ""),
                        }
                    )
            if include_history:
                existing_ids = {item["id"] for item in tasks}
                for kind in AI_TASK_LABELS:
                    saved = record.metadata.get("summary_job" if kind == "summary" else "ai_jobs", {})
                    if kind != "summary":
                        saved = saved.get(kind, {})
                    status = saved.get("status")
                    ident = f"{kind}:{record.id}"
                    if ident not in existing_ids and status in {"completed", "cancelled"} and not saved.get("task_hidden"):
                        note_meta = (record.metadata.get("ai_note_summary") or {}) if kind == "summary" else {}
                        figures_pending = (
                            bool(
                                note_meta.get("figures_pending")
                                if "figures_pending" in note_meta
                                else saved.get("figures_pending")
                            )
                            if kind == "summary"
                            else False
                        )
                        figures_pending_reason = (
                            str(note_meta.get("figures_pending_reason") or saved.get("figures_pending_reason") or "")
                            if figures_pending
                            else ""
                        )
                        entry = {
                            **base,
                            "id": ident,
                            "type": kind,
                            "label": AI_TASK_LABELS[kind],
                            **ai_provider_snapshot(kind),
                            "status": status,
                            "completed": saved.get("completed", 0),
                            "total": saved.get("total", 0),
                            "progress": 100 if status == "completed" else 0,
                            "updated_at": saved.get("updated_at", ""),
                            "error": "",
                            "actions": ["continue", "retry"] if status == "cancelled" else [],
                        }
                        if kind == "summary":
                            entry["figures_pending"] = figures_pending
                            entry["figures_pending_reason"] = figures_pending_reason
                            if status == "completed" and figures_pending:
                                entry["stage"] = "已完成（暂缺配图）"
                                if figures_pending_reason:
                                    entry["warnings"] = [figures_pending_reason]
                        tasks.append(entry)
        order = {"running": 0, "queued": 1, "waiting_retry": 2, "failed": 3, "interrupted": 4, "paused": 5, "pending": 6}
        return sorted(tasks, key=lambda item: (order.get(item["status"], 9), item.get("updated_at", "")), reverse=False)

    def compact_ai_tasks(include_history: bool = False) -> list[dict[str, Any]]:
        """Reuse unchanged idle summaries, without holding complete recordings."""
        signature = getattr(host.recording_store, "catalog_signature", None)
        owned = [
            *host.background_summary_tasks.values(),
            *host.background_ai_tasks.values(),
            *host.finalization_tasks.values(),
        ]
        owned.extend(
            task
            for session in host.live_sessions.values()
            for task in session.periodic_tasks.values()
            if task is not None
        )
        busy = bool(
            host.record_operations
            or host.running_batch_ids
            or host.model_manager.active_jobs
            or any(not task.done() for task in owned)
        )
        if signature is None or busy:
            host._idle_ai_task_cache.clear()
            return host._build_compact_ai_tasks(include_history)
        from sonalore_app.recording_catalog import file_stamp

        active = host.recording_store.active
        live_version = (
            (
                active.id,
                active.metadata.get("updated_at"),
                active.metadata.get("status"),
                active.metadata.get("sample_count"),
                len(active.segments),
            )
            if active is not None
            else None
        )
        visit = getattr(host.recording_store, "iter_records", host.recording_store.list_records)
        key = (
            id(host.recording_store),
            signature(),
            file_stamp(host.ai_preferences.path),
            live_version,
            getattr(visit, "__func__", visit),
        )
        cached = host._idle_ai_task_cache.get(bool(include_history))
        if cached is not None and cached[0] == key:
            return copy.deepcopy(cached[1])
        tasks = host._build_compact_ai_tasks(include_history)
        if len(json.dumps(tasks, ensure_ascii=False).encode("utf-8")) <= 4 * 1024 * 1024:
            host._idle_ai_task_cache[bool(include_history)] = (key, copy.deepcopy(tasks))
        else:
            host._idle_ai_task_cache.pop(bool(include_history), None)
        return tasks

    @router.get("/api/ai-tasks")
    async def ai_tasks() -> dict[str, Any]:
        tasks = host.compact_ai_tasks()
        return {
            "tasks": tasks,
            "active_count": len(tasks),
            "attention_count": sum(item["status"] in {"failed", "interrupted", "paused", "pending"} for item in tasks),
        }

    def _start_aux_ai_job(record: RecordingRecord, kind: str, runner: Any) -> bool:
        task_id = f"{kind}:{record.id}"
        current = host.background_ai_tasks.get(task_id)
        if current is not None and not current.done():
            return False
        host.require_recording_available(record.id)
        host.cancel_requested_tasks.discard(task_id)
        _update_ai_job(
            record,
            kind,
            status="queued",
            error="",
            error_kind="",
            started_at=local_now(),
            **({} if kind == "refinement" else {"completed": 0}),
            auto_retry_count=0,
            retry_in_seconds=0,
            pause_requested=False,
        )

        async def execute() -> None:
            automatic_attempt = 0
            try:
                while True:
                    try:
                        _update_ai_job(record, kind, status="running", error="", error_kind="", retry_in_seconds=0)
                        await runner()
                        _update_ai_job(
                            record,
                            kind,
                            status="completed",
                            error="",
                            error_kind="",
                            auto_retry_count=automatic_attempt,
                            retry_in_seconds=0,
                        )
                        return
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        error_kind = host._error_kind(exc)
                        automatic_attempt += 1
                        if host._may_auto_retry(exc) and automatic_attempt <= host._automatic_retry_limit(exc):
                            delay = host._automatic_retry_delay(automatic_attempt)
                            _update_ai_job(
                                record,
                                kind,
                                status="waiting_retry",
                                error=str(exc),
                                error_kind=error_kind,
                                auto_retry_count=automatic_attempt,
                                retry_in_seconds=delay,
                            )
                            await host.asyncio.sleep(delay)
                            continue
                        _update_ai_job(
                            record,
                            kind,
                            status="failed",
                            error=str(exc),
                            error_kind=error_kind,
                            auto_retry_count=automatic_attempt,
                            retry_in_seconds=0,
                        )
                        return
            except asyncio.CancelledError:
                job = _saved_ai_job(record, kind)
                paused = task_id in host.pause_requested_tasks or bool(job.get("pause_requested"))
                host.pause_requested_tasks.discard(task_id)
                _update_ai_job(
                    record,
                    kind,
                    status="paused" if paused else "cancelled" if task_id in host.cancel_requested_tasks else "interrupted",
                    error=(
                        "任务已暂停；已完成内容保留，可继续"
                        if paused
                        else "任务已取消；已完成内容保留，可继续"
                        if task_id in host.cancel_requested_tasks
                        else "任务已中断；已完成内容保留，可继续"
                    ),
                    error_kind=(
                        "paused"
                        if paused
                        else "cancelled"
                        if task_id in host.cancel_requested_tasks
                        else "service_interrupted"
                    ),
                    retry_in_seconds=0,
                    pause_requested=False,
                )
                raise
            finally:
                host.background_ai_tasks.pop(task_id, None)
                host.background_ai_records.pop(task_id, None)
                host.schedule_memory_cleanup()

        async def run() -> None:
            with track_ai_activity(task_id):
                await execute()

        task = asyncio.create_task(run())
        host.background_ai_tasks[task_id] = task
        host.background_ai_records[task_id] = record

        def cleanup(done: asyncio.Task[Any]) -> None:
            if host.background_ai_tasks.get(task_id) is not done:
                return
            host.background_ai_tasks.pop(task_id, None)
            host.background_ai_records.pop(task_id, None)
            if done.cancelled():
                current_record = host.recording_store.find(record.id)
                paused = task_id in host.pause_requested_tasks
                host.pause_requested_tasks.discard(task_id)
                if current_record is not None:
                    _update_ai_job(
                        current_record,
                        kind,
                        status="paused" if paused else "cancelled" if task_id in host.cancel_requested_tasks else "interrupted",
                        error=(
                            "任务已暂停，可继续"
                            if paused
                            else "任务已取消，可继续"
                            if task_id in host.cancel_requested_tasks
                            else "任务已中断，可继续"
                        ),
                        error_kind=(
                            "paused"
                            if paused
                            else "cancelled"
                            if task_id in host.cancel_requested_tasks
                            else "service_interrupted"
                        ),
                        retry_in_seconds=0,
                        pause_requested=False,
                    )

        task.add_done_callback(cleanup)
        return True

    async def _finalize_refinement_candidates(record, config):
        from sonalore_app.refinement import finalize_corrections

        finalize_corrections(record)

    async def _run_refinement_job_unlocked(record: RecordingRecord, config: dict[str, Any]) -> None:
        from sonalore_app.refinement import (
            commit_blocks,
            context_for,
            correction_affinity,
            restore_checkpoints,
            saved_progress,
        )

        if not config.get("_force_refinement"):
            restore_checkpoints(record)
        targets = _unrefined_segments(record)
        suppressed = [
            segment for segment in targets if _EMPTY_SPEECH_RE.fullmatch(str(segment.get("raw") or ""))
        ]
        if suppressed:
            for segment in suppressed:
                segment["ai_suppressed"] = True
                segment["ai_pending"] = False
                segment.pop("ai_error", None)
            record.save_all()
            suppressed_ids = {int(segment.get("id", 0)) for segment in suppressed}
            targets = [segment for segment in targets if int(segment.get("id", 0)) not in suppressed_ids]
        if not targets:
            await host._finalize_refinement_candidates(record, config)
            progress = saved_progress(record)
            _update_ai_job(
                record,
                "refinement",
                completed=progress["saved_segments"],
                total=progress["total_segments"],
                progress_unit="段",
                saved_segments=progress["saved_segments"],
                remaining_segments=0,
            )
            return
        context_window = context_window_for(config, "correction")
        long_context = uses_long_context_gemini(config, "correction")
        bounded_api = uses_api_gemini_correction(config)
        if bounded_api:
            config = {**config, "_correction_affinity": correction_affinity(record)}
        token_budget = api_rewrite_source_budget(config, "correction", 3_500 if long_context else 2_400)
        groups: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        current_tokens = 0
        for segment in targets:
            cost = host.estimate_tokens(str(segment.get("raw") or "")) + 24
            if current and current_tokens + cost > token_budget:
                groups.append(current)
                current, current_tokens = [], 0
            current.append(segment)
            current_tokens += cost
        if current:
            groups.append(current)
        progress = saved_progress(record)

        def update_progress():
            progress = saved_progress(record)
            _update_ai_job(
                record,
                "refinement",
                completed=progress["saved_segments"],
                total=progress["total_segments"],
                progress_unit="段",
                saved_segments=progress["saved_segments"],
                remaining_segments=progress["remaining_segments"],
                total_batches=len(groups),
                completed_batches=completed,
            )

        semaphore = asyncio.Semaphore(concurrency_for(config, "correction"))
        completed = 0
        stop_refinement = asyncio.Event()
        update_progress()

        async def process_group(index, group):
            nonlocal completed
            async with semaphore:
                if stop_refinement.is_set():
                    return
                group_config = json.loads(json.dumps(config))
                group_config["_preserve_segment_boundaries"] = True
                group_config["_transcript_context"] = context_for(record, group, context_window, config=config)
                from sonalore_app.transcription_assist.service import evidence_config

                group_config = await evidence_config(
                    record, group_config, "\n".join(str(s.get("raw") or "") for s in group), limit=12
                )
                installed = set()

                def checkpoint(blocks):
                    fresh = [b for b in blocks if not set(b["segment_ids"]) <= installed]
                    if not fresh:
                        return
                    commit_blocks(record, fresh)
                    installed.update(i for b in fresh for i in b["segment_ids"])
                    update_progress()

                try:
                    mapped = await host.polish_timestamped_segments_resilient(
                        group,
                        str(group[0].get("language") or ""),
                        group_config,
                        mode="correction",
                        on_checkpoint=checkpoint,
                    )
                except (AIRequestError, ValueError) as exc:
                    if bounded_api:
                        stop_refinement.set()
                        raise
                    if not is_recoverable_structured_error(exc):
                        raise

                    async def recover_parts(parts):
                        parts = [part for part in parts if int(part["id"]) not in installed]
                        if not parts:
                            return []
                        try:
                            result = await host.polish_timestamped_segments_resilient(
                                parts,
                                str(parts[0].get("language") or group[0].get("language") or ""),
                                group_config,
                                mode="correction",
                                on_checkpoint=checkpoint,
                            )
                            checkpoint(result)
                            return result
                        except Exception as part_exc:
                            if not is_recoverable_structured_error(part_exc):
                                raise
                            if len(parts) == 1:
                                current = next(
                                    (item for item in record.segments if int(item.get("id", 0)) == int(parts[0]["id"])),
                                    None,
                                )
                                if current is not None:
                                    current["ai_pending"] = False
                                    current["ai_error"] = str(part_exc)
                                    record.save_all()
                                return []
                            middle = len(parts) // 2
                            left_res, right_res = await asyncio.gather(
                                recover_parts(parts[:middle]),
                                recover_parts(parts[middle:]),
                                return_exceptions=True,
                            )
                            if isinstance(left_res, BaseException):
                                raise left_res
                            if isinstance(right_res, BaseException):
                                raise right_res
                            return [*left_res, *right_res]

                    mapped = await recover_parts(group)
                checkpoint(mapped)
                completed += 1
                update_progress()

        workers = [asyncio.create_task(process_group(index, group)) for index, group in enumerate(groups)]
        try:
            if bounded_api:
                await asyncio.gather(*workers)
            else:
                results = await asyncio.gather(*workers, return_exceptions=True)
                failures = [result for result in results if isinstance(result, BaseException)]
                if failures:
                    raise failures[0]
        finally:
            for worker in workers:
                if not worker.done():
                    worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            update_progress()

        await host._finalize_refinement_candidates(record, config)

    async def resume_correction_verifications():
        """Finalize legacy saved corrections locally, respecting explicit stops."""
        from sonalore_app.transcription_assist.routes import active_candidates

        def unfinished():
            return [
                r.id
                for r in getattr(host.recording_store, "iter_records", host.recording_store.list_records)()
                if r.metadata.get("status") == "completed" and active_candidates(r)
            ]

        # Runs right after a wake, when the page that caused it is still waiting.
        for ident in await asyncio.to_thread(unfinished):
            await host.queue_correction_verification(ident)

    async def queue_correction_verification(ident):
        from sonalore_app.refinement import finalize_corrections, saved_progress

        record = host.recording_store.find(ident)
        if record is None or record.metadata.get("status") != "completed" or host.recording_is_busy(ident):
            return
        job = _saved_ai_job(record, "refinement")
        if job.get("status") not in {None, "", "pending", "completed"}:
            return
        progress = saved_progress(record)
        if progress["remaining_segments"] or not progress["review_blocks"]:
            return
        try:
            result = finalize_corrections(record)
        except (ValueError, OSError) as exc:
            _update_ai_job(record, "refinement", status="failed", error=str(exc), error_kind="local_finalization")
            return
        if result["adopted"]:
            _update_ai_job(
                record,
                "refinement",
                status="completed",
                completed=progress["saved_segments"],
                total=progress["total_segments"],
                saved_segments=progress["saved_segments"],
                remaining_segments=0,
                progress_unit="段",
                error="",
                error_kind="",
                retry_in_seconds=0,
            )

    async def _run_refinement_job(record: RecordingRecord, config: dict[str, Any]) -> None:
        live_session = host.live_sessions.get(record.id)
        if live_session is None:
            await host._run_refinement_job_unlocked(record, config)
            return
        async with live_session.review_lock:
            await host._run_refinement_job_unlocked(record, config)

    async def _run_live_summary_job_unlocked(record: RecordingRecord, config: dict[str, Any]) -> None:
        config = {**config, "_live_summary": True}
        summaries, _ = _deduplicated_live_summaries(record)
        interval = _live_summary_interval(record, config)
        failed_ends = [int(round(float(item.get("end", 0)))) for item in summaries if item.get("ai_error")]
        restart_end = min(failed_ends) if failed_ends else None
        if restart_end is not None:
            summaries = [item for item in summaries if int(round(float(item.get("end", 0)))) < restart_end]
        previous_summary = next(
            (str(item.get("summary") or "") for item in reversed(summaries) if item.get("summary") and not item.get("ai_error")),
            "",
        )
        record.metadata["ai_summaries"] = summaries
        pending = due_summary_windows(record.segments, summaries, interval)
        _update_ai_job(record, "live_summary", total=len(summaries) + len(pending), completed=len(summaries))
        for index, (window_start, window_end, window_segments) in enumerate(pending):
            item: dict[str, Any] = {
                "id": f"{window_start}-{window_end}",
                "start": window_start,
                "end": window_end,
                "segment_ids": [int(segment["id"]) for segment in window_segments],
            }
            try:
                blocks = [
                    f"[{format_clock(float(segment.get('start', 0)))}–{format_clock(float(segment.get('end', 0)))}]\n"
                    f"{segment.get('corrected') or segment.get('raw') or ''}"
                    for segment in window_segments
                ]
                chunks = chunk_text_blocks(blocks, context_window_for(config, "review"))
                key_points: list[str] = []
                for chunk in chunks:
                    result = await host.summarize_transcript(chunk, previous_summary, config, provider_mode="review")
                    previous_summary = str(result["summary"])
                    key_points = list(result.get("key_points") or [])
                item.update(summary=previous_summary, key_points=key_points, parts=len(chunks))
                summaries.append(item)
                record.metadata["ai_summaries"] = summaries
                record.save_all()
                _update_ai_job(record, "live_summary", completed=len(summaries))
            except Exception as exc:
                item.update(ai_error=str(exc), error_kind=getattr(exc, "kind", "upstream"))
                summaries.append(item)
                record.metadata["ai_summaries"] = summaries
                record.save_all()
                raise

    async def _run_live_summary_job(record: RecordingRecord, config: dict[str, Any]) -> None:
        live_session = host.live_sessions.get(record.id)
        if live_session is None:
            await host._run_live_summary_job_unlocked(record, config)
            return
        async with live_session.summary_lock:
            await host._run_live_summary_job_unlocked(record, config)

    @router.post("/api/ai-tasks/action")
    async def ai_task_action(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        record_id = str(payload.get("recording_id") or "")
        kind = str(payload.get("type") or "")
        action = str(payload.get("action") or "")
        record = host.recording_store.find(record_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        owner_id = f"refinement:{record_id}"
        owner = host.background_ai_tasks.get(owner_id)
        if owner is not None and not owner.done():
            record = host.background_ai_records.get(owner_id, record)
        stream = host.course_stream_manager.jobs.get(record_id)
        if stream and stream.task and not stream.task.done():
            record = stream.record
        refinement_owner = host.background_ai_tasks.get(f"refinement:{record_id}")
        refinement_active = refinement_owner is not None and not refinement_owner.done()
        summary_dependency = bool(
            kind == "summary"
            and (
                refinement_active
                or (stream and stream.task and not stream.task.done() and record.metadata.get("status") == "completed")
            )
        )
        if kind == "refinement" and action in {"pause", "cancel"} and stream and stream.task and not stream.task.done():
            await stream.pause_correction(cancelled=action == "cancel")
            return {"paused" if action == "pause" else "cancelled": True, "asr_continues": True}
        if record_id in host.running_batch_ids and not (
            kind == "summary"
            and (action in {"pause", "cancel"} and record_id in host.background_summary_tasks or summary_dependency)
        ):
            raise HTTPException(409, "课程正在转写或补齐，请完成后再操作 AI 任务")
        if kind == "remote_asr":
            if action not in {"pause", "cancel", "retry", "continue"}:
                raise HTTPException(400, "待补转任务操作无效")
            record.metadata.setdefault("remote_backlog", {}).update(
                status={"pause": "paused", "cancel": "cancelled"}.get(action, "pending")
            )
            record.save_metadata()
            return {"saved": True, "audio_preserved": True}
        if kind not in AI_TASK_LABELS or action not in {"retry", "regenerate", "continue", "pause", "cancel"}:
            raise HTTPException(status_code=400, detail="AI 任务操作无效")
        if action == "pause":
            if kind == "summary":
                host.pause_requested_tasks.add(f"summary:{record_id}")
                saved = record.metadata.setdefault("summary_job", {})
                saved["pause_requested"] = True
                saved["updated_at"] = local_now()
                record.save_metadata()
                task = host.background_summary_tasks.get(record_id)
                if task and not task.done():
                    task.cancel()
                    return {"paused": True}
                direct = host.summary_jobs.get(record_id)
                if direct and not direct["task"].done():
                    direct["task"].cancel()
                    return {"paused": True}
                saved.update(
                    status="paused",
                    error="任务已暂停；已完成内容保留，可继续",
                    error_kind="paused",
                    retry_in_seconds=0,
                    pause_requested=False,
                    updated_at=local_now(),
                )
                record.save_metadata()
                host.pause_requested_tasks.discard(f"summary:{record_id}")
                return {"paused": True}
            saved = _saved_ai_job(record, kind)
            host.pause_requested_tasks.add(f"{kind}:{record_id}")
            saved["pause_requested"] = True
            record.save_metadata()
            task = host.background_ai_tasks.get(f"{kind}:{record_id}")
            if task and not task.done():
                task.cancel()
                return {"paused": True}
            live_session = host.live_sessions.get(record_id)
            periodic_kind = "review" if kind == "refinement" else "summary"
            periodic = live_session.periodic_tasks.get(periodic_kind) if live_session else None
            if periodic and not periodic.done():
                live_session.periodic_dirty[periodic_kind] = False
                periodic.cancel()
            _update_ai_job(
                record,
                kind,
                status="paused",
                error="任务已暂停；已完成内容保留，可继续",
                error_kind="paused",
                retry_in_seconds=0,
                pause_requested=False,
            )
            host.pause_requested_tasks.discard(f"{kind}:{record_id}")
            return {"paused": True}
        if action == "cancel":
            host.cancel_requested_tasks.add(f"{kind}:{record_id}")
            host.pause_requested_tasks.discard(f"{kind}:{record_id}")
            if kind == "summary":
                return await host.cancel_summary(record_id)
            task = host.background_ai_tasks.get(f"{kind}:{record_id}")
            if task and not task.done():
                task.cancel()
                return {"cancelled": True}
            live_session = host.live_sessions.get(record_id)
            periodic_kind = "review" if kind == "refinement" else "summary"
            periodic = live_session.periodic_tasks.get(periodic_kind) if live_session else None
            if periodic and not periodic.done():
                live_session.periodic_dirty[periodic_kind] = False
                periodic.cancel()
                _update_ai_job(
                    record,
                    kind,
                    status="cancelled",
                    error="任务已取消；已完成内容保留，可继续",
                    error_kind="cancelled",
                )
                return {"cancelled": True}
            saved = _saved_ai_job(record, kind)
            if (
                saved.get("status") in {"waiting_retry", "paused", "failed", "interrupted", "pending"}
                or (
                    kind == "live_summary"
                    and any(
                        isinstance(item, dict) and item.get("ai_error")
                        for item in record.metadata.get("ai_summaries") or []
                    )
                )
                or (kind == "refinement" and _unrefined_segments(record))
            ):
                _update_ai_job(
                    record,
                    kind,
                    status="cancelled",
                    error="任务已取消；已完成内容仍然保留",
                    error_kind="cancelled",
                )
                return {"cancelled": True}
            raise HTTPException(status_code=409, detail="任务当前没有运行")
        existing = (
            host.background_summary_tasks.get(record_id)
            if kind == "summary"
            else host.background_ai_tasks.get(f"{kind}:{record_id}")
        )
        if existing is not None and not existing.done():
            if existing.cancelling():
                await asyncio.wait({existing}, timeout=3)
                current = (
                    host.background_summary_tasks.get(record_id)
                    if kind == "summary"
                    else host.background_ai_tasks.get(f"{kind}:{record_id}")
                )
                if current is not None and current is not existing and not current.done():
                    return {"accepted": False, "reason": "任务已由其他请求继续，请刷新查看进度"}
            if not existing.done():
                return {"accepted": False, "reason": "任务仍在运行或保存暂停进度，请稍后再试"}
            record = host.recording_store.find(record_id) or record
        if not summary_dependency:
            host.require_recording_available(record_id)
        try:
            config = host._saved_ai_task_config(record, kind)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if kind == "refinement" and record.metadata.get("status") in {"active", "processing"}:
            raise HTTPException(status_code=409, detail="请先结束当前录音，再重新精修尚未完成的段落")
        course = record.metadata.get("course_settings") or {}
        config.setdefault("terminology", course.get("terminology") or [])
        if kind == "refinement":
            config["_parallel_refinement"] = True
        saved_summary = record.metadata.get("summary_job") or {}
        resume_abstract = kind == "summary" and action != "regenerate" and host._summary_abstract_pending(record)
        selection_meta = record.metadata.get("review_material_selection")
        pending_manual = (
            isinstance(selection_meta, dict)
            and selection_meta.get("source") == "manual"
            and selection_meta.get("pending") is True
        )
        material_recovery = (
            kind == "summary"
            and action in {"continue", "retry"}
            and not resume_abstract
            and host._needs_material_recovery(saved_summary)
        )
        figure_recovery = (
            kind == "summary"
            and action in {"continue", "retry"}
            and not resume_abstract
            and host._needs_material_recovery(saved_summary, markers=host._FIGURE_DEADLOCK_MARKERS)
        )
        effective_regenerate = (action == "regenerate") or material_recovery or figure_recovery
        if action == "regenerate" and kind == "summary":
            config["_summary_force_chunk_tokens"] = 6000
        if action == "regenerate":
            if kind == "refinement" and not uses_api_gemini_correction(config):
                ai = config.get("ai") if isinstance(config.get("ai"), dict) else {}
                provider = ai.get("correction_provider")
                if not isinstance(provider, dict):
                    provider = ai
                provider["concurrency"] = max(4, int(provider.get("concurrency") or 0))
        if action in {"retry", "regenerate"} or material_recovery or figure_recovery:
            if kind == "summary":
                if not resume_abstract:
                    config["_note_validation_retry_round"] = str(time.time_ns())
                    record.metadata.pop("ai_note_summary_draft", None)
            elif kind == "live_summary":
                record.metadata["ai_summaries"] = []
            else:
                if action == "regenerate":
                    from sonalore_app.durable import atomic_json

                    atomic_json(
                        record.directory / ".refinement-history" / ("before-regenerate-" + str(time.time_ns()) + ".json"),
                        {"metadata": record.metadata, "segments": record.segments},
                    )
                    config["_force_refinement"] = True
                    record.metadata["refinement_epoch"] = str(time.time_ns())
                    record.metadata["ai_reviews"] = []
                    record.metadata.pop("ai_global_rewrite", None)
                    for segment in record.segments:
                        segment.pop("corrected", None)
                        segment.pop("translation", None)
                        segment.pop("correction_review", None)
                        segment.pop("ai_error", None)
                        segment["ai_pending"] = True
            record.save_all()
        if kind == "summary":
            preserve_pending = bool((material_recovery or figure_recovery) and pending_manual)
            coverage = (
                "lesson"
                if (action == "regenerate" or (material_recovery and not pending_manual and host._has_transcript_text(record)))
                else saved_summary.get("material_coverage", "lesson")
            )
            summary_payload = {
                "config": config,
                "regenerate": effective_regenerate,
                "_preserve_review_materials": bool(figure_recovery and not pending_manual),
                "preserve_pending_materials": preserve_pending,
                "custom_prompt": saved_summary.get("custom_prompt", ""),
                "material_coverage": coverage,
                "_resume_abstract": resume_abstract,
                "summary_system_prompt": config.get("_note_summary_system_prompt") or DEFAULT_NOTE_SUMMARY_PROMPT,
                "abstract_system_prompt": config.get("_note_abstract_system_prompt") or DEFAULT_NOTE_ABSTRACT_PROMPT,
            }
            host.start_summary_job(record, summary_payload)
            return {"accepted": True}
        if kind == "refinement":
            job_runner = lambda: host._run_refinement_job(record, config)
        else:
            job_runner = lambda: host._run_live_summary_job(record, config)
        accepted = host._start_aux_ai_job(record, kind, job_runner)
        return {"accepted": accepted}

    @router.post("/api/ai-tasks/bulk-action")
    async def bulk_ai_task_action(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        action = str(payload.get("action") or "")
        items = payload.get("items")
        if action not in {"continue", "pause", "retry"} or not isinstance(items, list):
            raise HTTPException(status_code=400, detail="批量 AI 任务操作无效")
        if len(items) > 200:
            raise HTTPException(status_code=400, detail="单次最多处理 200 个 AI 任务")
        results: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            request = {**item, "action": action}
            try:
                result = await host.ai_task_action(request)
                results.append(
                    {
                        "recording_id": str(item.get("recording_id") or ""),
                        "type": str(item.get("type") or ""),
                        "ok": True,
                        "result": result,
                    }
                )
            except HTTPException as exc:
                results.append(
                    {
                        "recording_id": str(item.get("recording_id") or ""),
                        "type": str(item.get("type") or ""),
                        "ok": False,
                        "error": str(exc.detail),
                    }
                )
        return {
            "requested": len(items),
            "accepted": sum(bool(item.get("ok")) for item in results),
            "failed": sum(not bool(item.get("ok")) for item in results),
            "results": results,
        }

    for name, value in {
        "AI_TASK_LABELS": AI_TASK_LABELS,
        "_BUSY_STATUS_KEEP": _BUSY_STATUS_KEEP,
        "_EMPTY_SPEECH_RE": _EMPTY_SPEECH_RE,
        "REFINEMENT_MAX_REQUEST_SECONDS": REFINEMENT_MAX_REQUEST_SECONDS,
        "_idle_ai_task_cache": _idle_ai_task_cache,
        "_saved_ai_job": _saved_ai_job,
        "_update_ai_job": _update_ai_job,
        "_deduplicated_live_summaries": _deduplicated_live_summaries,
        "_unique_errors": _unique_errors,
        "_first_error": _first_error,
        "_kind_for": _kind_for,
        "_displayed_ai_status": _displayed_ai_status,
        "_task_error_view": _task_error_view,
        "_summary_error_view": _summary_error_view,
        "_build_compact_ai_tasks": _build_compact_ai_tasks,
        "compact_ai_tasks": compact_ai_tasks,
        "ai_tasks": ai_tasks,
        "_start_aux_ai_job": _start_aux_ai_job,
        "_unrefined_segments": _unrefined_segments,
        "_run_refinement_job_unlocked": _run_refinement_job_unlocked,
        "_finalize_refinement_candidates": _finalize_refinement_candidates,
        "resume_correction_verifications": resume_correction_verifications,
        "queue_correction_verification": queue_correction_verification,
        "_run_refinement_job": _run_refinement_job,
        "_live_summary_interval": _live_summary_interval,
        "_run_live_summary_job_unlocked": _run_live_summary_job_unlocked,
        "_run_live_summary_job": _run_live_summary_job,
        "ai_task_action": ai_task_action,
        "bulk_ai_task_action": bulk_ai_task_action,
    }.items():
        setattr(host, name, value)

    return router
