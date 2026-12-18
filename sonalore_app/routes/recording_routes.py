"""Recording CRUD, discard, downloads, live finalization, and batch transcription routes."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from sonalore_app.live_session import TranscriptionSession
from sonalore_app.manual_course import course_time_for_upload
from sonalore_app.review import bisect_audio_range, has_repetitive_tail, trim_repetitive_tail
from sonalore_app.settings import (
    DEFAULT_AI_SYSTEM_PROMPT,
    DEFAULT_ASR_PARAMS,
    DEFAULT_LIVE_PARAMS,
    SAMPLE_RATE,
    normalize_asr_params,
    normalize_live_params,
)
from sonalore_app.storage import RecordingRecord, format_clock, local_now, safe_component
from sonalore_app.terminology import (
    asr_params_with_terminology,
    asr_terminology_context,
    normalize_terminology,
)


class EphemeralFileResponse(FileResponse):
    """Delete a generated download file after its response finishes or disconnects."""

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await asyncio.to_thread(Path(self.path).unlink, missing_ok=True)


def stream_event(event_type: str, **payload: Any) -> bytes:
    return (json.dumps({"type": event_type, **payload}, ensure_ascii=False) + "\n").encode("utf-8")


def redacted_batch_config(config: dict[str, Any]) -> dict[str, Any]:
    saved = json.loads(json.dumps(config))
    ai = saved.get("ai") if isinstance(saved.get("ai"), dict) else {}
    ai.pop("api_key", None)
    for provider_name, provider in ai.items():
        if provider_name.endswith("_provider") and isinstance(provider, dict):
            provider.pop("api_key", None)
    saved["ai"] = ai
    saved.pop("type", None)
    return saved


def register_recording_routes(host) -> APIRouter:
    router = APIRouter()

    @router.patch("/api/recordings/{session_id}")
    @host.recording_operation
    async def update_recording(session_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        title = str(payload.get("title") or record.metadata.get("title") or "").strip()
        category = str(payload.get("category") or record.metadata.get("category") or "未分类")
        try:
            from sonalore_app.chapter_routes import manual_chapter_fields, save_chapter_fields

            chapter = (
                manual_chapter_fields(
                    record,
                    payload.get("chapters", payload.get("chapter")),
                    payload.get("chapter_sections"),
                )
                if "chapters" in payload or "chapter" in payload
                else None
            )
            updated = (
                host.recording_store.update(session_id, title, category)
                if ("title" in payload or "category" in payload)
                else record
            )
            if chapter is not None:
                save_chapter_fields(updated, chapter)
            host.ideashell_edit_push.note_edited(updated)
            return {"session": updated.public(), **host.app_settings.public()}
        except (ValueError, TypeError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/api/recordings/{session_id}")
    @host.recording_operation
    async def delete_recording(session_id: str) -> dict[str, Any]:
        try:
            trashed_path = host.recording_store.delete(session_id)
            return {
                "deleted": True,
                "recoverable": True,
                "message": "录音已移到系统废纸篓",
                "trashed_path": str(trashed_path),
            }
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def _quiesce_discarded_recording(record, session):
        """Drain target writers; never cancel an AAC or accepted inference thread."""
        from sonalore_app.recording_discard import finish_owned

        if session is not None:
            session.reset_audio()
        finalizer = host.finalization_tasks.get(record.id)
        if finalizer is not None and not finalizer.done():
            await finish_owned(finalizer)
        if session is not None:
            await session.drain(include_ai=False)
            await session.suspend_ai_for_archive()
        pending = [host.background_summary_tasks.get(record.id)]
        pending.extend(task for key, task in host.background_ai_tasks.items() if key.endswith(":" + record.id))
        summary = host.summary_jobs.get(record.id)
        if summary:
            pending.append(summary.get("task"))
        for task in set(pending):
            if task is not None and task is not asyncio.current_task() and not task.done():
                task.cancel()
                try:
                    await finish_owned(task)
                except asyncio.CancelledError:
                    if not task.done():
                        raise
                except Exception:
                    pass
        from sonalore_app.classroom_intelligence.store import read_notes_doc

        intelligence = host.intelligence_router.intelligence_service
        for note in read_notes_doc(record).get("notes", []):
            await intelligence.cancel_task(note["id"])
        while record.id in host.record_operations or record.id in host.classroom_chat_running:
            await asyncio.sleep(0.05)

    @router.post("/api/recordings/{session_id}/discard")
    async def discard_recording(session_id: str, payload: dict[str, Any] = Body(...)):
        if payload.get("confirmed") is not True or payload.get("expected_session_id") != session_id:
            raise HTTPException(400, "请再次确认要丢弃的具体录音")
        from sonalore_app.live_ownership import control_lock

        async with control_lock():
            try:
                result = host.recording_discard.start(session_id)
            except FileNotFoundError as exc:
                raise HTTPException(404, str(exc)) from exc
            except (ValueError, OSError) as exc:
                raise HTTPException(409, str(exc)) from exc
        return JSONResponse(result, status_code=202 if result["status"] == "discarding" else 200)

    @router.get("/api/recordings/{session_id}/discard")
    async def discarded_recording_status(session_id: str):
        try:
            return host.recording_discard.snapshot(session_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get("/api/session")
    async def current_session() -> dict[str, Any]:
        record = host.recording_store.active
        return {
            "active": bool(record and record.metadata.get("status") == "active"),
            "session": record.public() if record else None,
        }

    @router.get("/api/recordings/{session_id}")
    async def get_recording(session_id: str) -> dict[str, Any]:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        return {"session": record.public()}

    @router.post("/api/recordings/{session_id}/segments/{segment_id}/retry-ai")
    @host.recording_operation
    async def retry_segment_ai(
        session_id: str,
        segment_id: int,
        payload: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        """Retry one failed sentence correction/translation without rebuilding the note."""
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这条录音")
        segment = next(
            (item for item in record.segments if int(item.get("id", -1)) == int(segment_id)),
            None,
        )
        if segment is None:
            raise HTTPException(status_code=404, detail="没有找到这段转写")
        raw_text = str(segment.get("raw") or "").strip()
        if not raw_text:
            raise HTTPException(status_code=400, detail="这段没有可供 AI 处理的原始转写")

        key = (record.id, int(segment_id))
        lock = host.segment_retry_locks.setdefault(key, asyncio.Lock())
        async with lock:
            if segment.get("ai_pending"):
                raise HTTPException(status_code=409, detail="这段正在处理中，请稍候")

            live_session = host.live_sessions.get(record.id)
            if record.metadata.get("status") == "active" and live_session is not None:
                config = json.loads(json.dumps(live_session.config))
            else:
                provided = payload.get("config") if isinstance(payload, dict) else None
                config = json.loads(json.dumps(provided)) if isinstance(provided, dict) else {}
                if not config:
                    saved = record.metadata.get("batch_options")
                    config = json.loads(json.dumps(saved)) if isinstance(saved, dict) else {}
                if record.metadata.get("kind") == "upload":
                    config["_batch_segment_mode"] = True

            course = record.metadata.get("course_settings") or {}
            try:
                config = host.ai_preferences.task_config(
                    config,
                    course=course,
                    operation="segment",
                )
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            config.setdefault("terminology", course.get("terminology") or [])

            if not bool(config.get("ai_correction")) and str(config.get("translation", "off")) == "off":
                raise HTTPException(status_code=400, detail="请先开启 AI 修正或翻译")

            previous = [
                str(item.get("corrected") or item.get("raw") or "")
                for item in record.segments
                if int(item.get("id", 0)) < int(segment_id)
            ]
            ai_options = config.get("ai") if isinstance(config.get("ai"), dict) else {}
            try:
                history_chars = max(0, min(int(ai_options.get("history_chars", 2000)), 12_000))
            except (TypeError, ValueError):
                history_chars = 2000
            config["_transcript_context"] = "\n".join(previous)[-history_chars:] if history_chars else ""
            segment["ai_requested"] = {
                "correction": bool(config.get("ai_correction")),
                "translation": str(config.get("translation", "off")),
            }
            segment["ai_pending"] = True
            segment.pop("ai_error", None)
            record.upsert_segment(segment)
            try:
                enrichment = await host.polish_and_translate(
                    raw_text,
                    str(segment.get("language") or ""),
                    config,
                )
                segment.update(enrichment)
                if not host.segment_ai_complete(segment, config):
                    raise RuntimeError("AI 返回结果缺少所需的修正或翻译字段，原文已保留")
                segment["ai_pending"] = False
                segment.pop("ai_error", None)
                record.upsert_segment(segment)
                return {"success": True, "segment": segment}
            except Exception as exc:
                segment["ai_pending"] = False
                segment["ai_error"] = str(exc)
                segment["error_kind"] = str(getattr(exc, "kind", "upstream"))
                record.upsert_segment(segment)
                return {
                    "success": False,
                    "segment": segment,
                    "error": str(exc),
                    "error_kind": str(getattr(exc, "kind", "upstream")),
                }

    @router.get("/api/recordings/{session_id}/download/{kind}")
    @host.recording_operation
    async def download_recording(session_id: str, kind: str) -> FileResponse:
        record = host.recording_store.find(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="没有找到这次录音")
        if session_id in host.running_batch_ids:
            raise HTTPException(409, "课次正在补齐或归档，请稍后再下载")
        if record.metadata.get("status") != "completed":
            raise HTTPException(status_code=409, detail="请先结束并保存录音，再下载文件")
        if kind == "bundle":
            export = asyncio.create_task(asyncio.to_thread(record.make_bundle))
            cancelled = False
            while True:
                try:
                    path = await asyncio.shield(export)
                    break
                except asyncio.CancelledError:
                    if export.cancelled():
                        raise
                    cancelled = True
            if cancelled:
                path.unlink(missing_ok=True)
                raise asyncio.CancelledError
            filename = f"{session_id}-录音与转写.zip"
            media_type = "application/zip"
        elif kind == "audio":
            path = record.ensure_aac()
            filename = f"{session_id}{path.suffix}"
            media_type = {
                ".aac": "audio/aac",
                ".wav": "audio/wav",
                ".m4a": "audio/mp4",
                ".mp3": "audio/mpeg",
            }.get(path.suffix.lower(), "application/octet-stream")
        elif kind == "ai-summary":
            if not str(host._saved_note_summary(record).get("summary") or "").strip():
                raise HTTPException(status_code=404, detail="还没有课后复习笔记")
            record.save_summary_markdown()
            path = record.ai_summary_path
            filename = f"{safe_component(str(record.metadata.get('title') or session_id), session_id)}-课后复习笔记.md"
            media_type = "text/markdown; charset=utf-8"
        elif kind == "transcript":
            record.save_transcripts()
            path = record.transcript_path
            filename = f"{session_id}-转写.txt"
            media_type = "text/plain; charset=utf-8"
        elif kind == "raw-transcript":
            record.save_transcripts()
            path = record.raw_transcript_path
            filename = f"{safe_component(str(record.metadata.get('title') or session_id), session_id)}-原始转写.txt"
            media_type = "text/plain; charset=utf-8"
        elif kind == "corrected-transcript":
            record.save_transcripts()
            path = record.corrected_transcript_path
            filename = f"{safe_component(str(record.metadata.get('title') or session_id), session_id)}-AI修正后文本.txt"
            media_type = "text/plain; charset=utf-8"
        elif kind == "json":
            record.save_transcripts()
            path = record.transcript_json_path
            if not path.exists():
                raise HTTPException(status_code=404, detail="文件尚未生成")
            filename = f"{session_id}-转写.json"
            fd, tmp_json = tempfile.mkstemp(
                prefix=f"sonalore-json-{safe_component(session_id, 'recording')}-",
                suffix=".export",
            )
            os.close(fd)
            Path(tmp_json).write_bytes(path.read_bytes())
            return EphemeralFileResponse(
                tmp_json,
                filename=filename,
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )
        else:
            raise HTTPException(status_code=404, detail="不支持的下载类型")
        if not path.exists():
            raise HTTPException(status_code=404, detail="文件尚未生成")
        if kind == "bundle":
            return EphemeralFileResponse(
                path,
                filename=filename,
                media_type=media_type,
                headers={"Cache-Control": "no-store"},
            )
        return FileResponse(path, filename=filename, media_type=media_type, headers={"Cache-Control": "no-store"})

    async def begin_recording_end(session: TranscriptionSession, summary_payload: dict[str, Any]) -> None:
        record = session.recording or host.recording_store.active
        if record is None:
            raise ValueError("没有需要结束的录音")
        if record.id in host.finalization_tasks:
            await session.send({"type": "ending", "session": record.public()})
            return
        session.recording = record
        session.accepting_audio = False
        record.metadata["finalization"] = {"status": "running", "started_at": local_now(), "error": ""}
        record.metadata["summary_job"] = {"status": "queued", "automatic": True, "error": ""}
        record.save_metadata()

        async def finish() -> None:
            try:
                await session.pause(send_status=False)
                if record.metadata.get("pending_segments") and not session.tasks:
                    session.recovered = False
                await session.recover_pending()
                await session.drain(include_ai=False)
                await session.suspend_ai_for_archive()
                auxiliary = [
                    task
                    for key, task in host.background_ai_tasks.items()
                    if key.endswith(":" + record.id) and not task.done()
                ]
                if auxiliary:
                    for task in auxiliary:
                        task.cancel()
                    await asyncio.gather(*auxiliary, return_exceptions=True)
                if record.metadata.get("pending_segments"):
                    raise RuntimeError("部分录音尚未成功转写，音频已保留，请重试结束保存")
                completion = asyncio.create_task(asyncio.to_thread(record.complete))
                cancelled = False
                while True:
                    try:
                        await asyncio.shield(completion)
                        break
                    except asyncio.CancelledError:
                        if completion.cancelled():
                            raise
                        cancelled = True
                if cancelled:
                    raise asyncio.CancelledError
                record.metadata["finalization"].update(status="completed", updated_at=local_now())
                record.save_metadata()
                if host.recording_store.active is record:
                    host.recording_store.active = None
                await session.send({"type": "ended", "session": record.public()})
                session.recording = None
                host.live_sessions.pop(record.id, None)
                summary_intent = record.metadata.get("summary_job") or {}
                if not summary_intent.get("cancel_requested"):
                    try:
                        host.start_summary_job(record, summary_payload, automatic=True)
                    except Exception as exc:
                        record.metadata["summary_job"] = {
                            "status": "failed",
                            "automatic": True,
                            "error": "录音已保存；总结未提交，请保存 AI 设置后重试：" + str(getattr(exc, "detail", exc)),
                            "error_kind": "configuration",
                            "updated_at": local_now(),
                        }
                        record.save_metadata()
                else:
                    asyncio.get_running_loop().call_soon(
                        lambda: asyncio.create_task(host.queue_correction_verification(record.id))
                    )
            except asyncio.CancelledError:
                record.metadata["finalization"].update(status="interrupted", error="服务已关闭，请继续结束保存")
                record.save_metadata()
                raise
            except Exception as exc:
                record.metadata["finalization"].update(status="failed", error=str(exc))
                record.save_metadata()
                await session.send({"type": "end_error", "message": str(exc)})
            finally:
                host.finalization_tasks.pop(record.id, None)

        task = asyncio.create_task(finish())
        host.finalization_tasks[record.id] = task

        def cleanup(done: asyncio.Task[Any]) -> None:
            if host.finalization_tasks.get(record.id) is not done:
                return
            host.finalization_tasks.pop(record.id, None)
            if done.cancelled():
                record.metadata["finalization"].update(status="interrupted", error="保存已中断，请继续结束保存")
                record.save_metadata()

        task.add_done_callback(cleanup)
        await session.send({"type": "ending", "session": record.public()})

    async def prepare_course_resume(session_id):
        task = host.background_ai_tasks.get("refinement:" + session_id)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def batch_transcription_stream(
        temp_path: Path | None,
        original_filename: str,
        config: dict[str, Any],
        existing_record: RecordingRecord | None = None,
        preserve_source: bool = False,
    ):
        from sonalore_app.remote_operations import saved_config

        config = dict(config)
        config["inference_settings"] = local_config = saved_config()
        record: RecordingRecord | None = existing_record
        pipeline = None
        warmup = None
        inference_task = None
        asr_owned = True
        host.model_manager.active_jobs += 1
        host.model_manager.cancel_unload()
        started_processing = time.monotonic()
        try:
            source_path = temp_path
            canonical = Path(config["_remote_operation_dir"]) / "audio.wav" if config.get("_remote_operation_dir") else None
            if canonical is not None and canonical.is_file():
                source_path = canonical
            if record is not None:
                if source_path is None or not source_path.is_file():
                    source_path = record.audio_path
                record.metadata["status"] = "processing"
                record.metadata.pop("error", None)
                record.metadata["updated_at"] = local_now()
                record.save_all()
            if source_path is None or not source_path.exists():
                raise ValueError("找不到可恢复的 AAC 录音文件")

            yield stream_event(
                "progress",
                progress=3,
                stage="正在解码录音" if existing_record is None else "正在恢复并解码 AAC",
                filename=original_filename,
            )
            audio = await asyncio.to_thread(host.decode_audio_file, source_path)
            duration = len(audio) / SAMPLE_RATE
            if duration < 0.2:
                raise ValueError("录音时间太短")
            if duration > 2 * 60 * 60:
                raise ValueError("单个录音最长支持 2 小时")

            warmup = asyncio.create_task(host.model_manager.load())

            if record is None:
                title = str(config.get("title") or Path(original_filename).stem or "上传录音").strip()
                category = str(config.get("category") or "未分类")
                yield stream_event("progress", progress=7, stage="正在归档为 AAC", duration=round(duration, 1))
                creation = asyncio.create_task(
                    asyncio.to_thread(
                        host.recording_store.create_upload,
                        source_path,
                        original_filename,
                        duration,
                        title,
                        category,
                        session_id=config.get("_upload_recording_id"),
                        course_time=course_time_for_upload(config, original_filename),
                    )
                )
                cancelled = False
                while True:
                    try:
                        record = await asyncio.shield(creation)
                        break
                    except asyncio.CancelledError:
                        cancelled = True
                if cancelled:
                    yield stream_event("accepted", session=record.public(include_segments=False))
                    raise asyncio.CancelledError
            host.running_batch_ids.add(record.id)
            yield stream_event("accepted", session=record.public(include_segments=False))
            ai_options = config.get("ai") if isinstance(config.get("ai"), dict) else {}
            record.metadata["course_settings"] = {
                "asr_prompt": str(config.get("context") or ""),
                "terminology": normalize_terminology(config.get("terminology")),
                "asr_params": normalize_asr_params(
                    asr_params_with_terminology(config.get("asr_params"), config.get("terminology")),
                    DEFAULT_ASR_PARAMS["max_tokens"],
                ),
                "live_params": normalize_live_params(
                    {key: config.get(key, value) for key, value in DEFAULT_LIVE_PARAMS.items()}
                ),
                "ai_system_prompt": str(ai_options.get("system_prompt") or DEFAULT_AI_SYSTEM_PROMPT),
            }
            record.metadata["inference_settings"] = local_config
            record.metadata.setdefault("inference_attempts", []).append(
                {"config_snapshot": local_config, "started_at": local_now()}
            )
            record.metadata["batch_options"] = redacted_batch_config(config)
            record.metadata.setdefault("ai_groups", [])
            corrupt_segments = [
                segment for segment in record.segments if has_repetitive_tail(str(segment.get("raw") or ""))
            ]
            if corrupt_segments:
                rewind_seconds = min(float(segment.get("start", 0)) for segment in corrupt_segments)
                removed_ids = {
                    int(segment.get("id", 0))
                    for segment in record.segments
                    if float(segment.get("start", 0)) >= rewind_seconds
                }
                record.segments = [
                    segment for segment in record.segments if float(segment.get("start", 0)) < rewind_seconds
                ]
                record.metadata["ai_groups"] = [
                    group
                    for group in record.metadata.get("ai_groups", [])
                    if isinstance(group, dict)
                    and not removed_ids.intersection(int(value) for value in group.get("segment_ids", []))
                ]
                record.metadata["next_segment_id"] = max(
                    [int(segment.get("id", 0)) for segment in record.segments] + [0]
                ) + 1
                record.save_all()
                yield stream_event(
                    "retry",
                    progress=10 + round(58 * rewind_seconds / max(duration, 0.01)),
                    stage=f"发现历史重复段，正从 {format_clock(rewind_seconds)} 回退重转",
                    start=rewind_seconds,
                    end=duration,
                )
            completed_end = max(
                max((float(segment.get("end", 0)) for segment in record.segments), default=0.0),
                0.0
                if corrupt_segments
                else float(record.metadata.get("batch_progress", {}).get("completed_seconds", 0)),
            )
            start_sample = min(len(audio), max(0, int(round(completed_end * SAMPLE_RATE))))
            record.metadata["batch_progress"] = {
                "stage": "asr",
                "audio_duration": round(duration, 2),
                "completed_seconds": round(completed_end, 2),
                "percent": round(68 * start_sample / max(1, len(audio)), 1),
                "message": "正在从上次成功位置继续" if start_sample else "正在分段转写",
            }
            record.save_all()
            yield stream_event(
                "session",
                progress=10 + round(58 * start_sample / max(1, len(audio))),
                stage="从上次成功位置继续" if start_sample else "开始智能分段转写",
                session=record.public(include_segments=False),
            )

            needs_ai = bool(config.get("ai_correction")) or config.get("translation", "off") != "off"
            if needs_ai:
                pipeline = host.SegmentCorrectionPipeline(record, config)
                for saved_segment in list(record.segments):
                    if not host.segment_ai_complete(saved_segment, config):
                        await pipeline.submit(saved_segment)

            record.metadata["inference"] = {
                "provider": "local",
                "fallback": False,
                "config_snapshot": local_config,
                "metrics": {
                    "model": str(getattr(host.model_manager, "model_path", Path("未知模型")).name),
                    "dtype": getattr(host.model_manager, "dtype", "bfloat16"),
                    "device": getattr(host.model_manager, "device", "Apple Silicon MLX"),
                    "gpu_release_state": "unknown",
                },
            }
            record.metadata["inference_attempts"][-1]["actual"] = record.metadata["inference"]
            record.save_metadata()
            ranges = deque(host.vad_split_ranges(audio, start_sample=start_sample))
            estimated_total = len(record.segments) + len(ranges)
            while ranges:
                segment_start_sample, segment_end_sample = ranges.popleft()
                if (
                    getattr(host.model_manager, "realtime_pending", False)
                    and segment_end_sample - segment_start_sample > 25 * SAMPLE_RATE
                ):
                    ranges.appendleft((segment_start_sample + 25 * SAMPLE_RATE, segment_end_sample))
                    segment_end_sample = segment_start_sample + 25 * SAMPLE_RATE
                block = audio[segment_start_sample:segment_end_sample]
                block_duration = len(block) / SAMPLE_RATE
                max_tokens = min(1_536, max(256, int(block_duration * 10) + 128))
                metrics: dict[str, Any] = {}
                try:
                    inference_task = asyncio.create_task(
                        host.model_manager.transcribe(
                            block,
                            config.get("language"),
                            asr_terminology_context(str(config.get("context", "")), config.get("terminology")),
                            max_tokens=max_tokens,
                            asr_params=asr_params_with_terminology(config.get("asr_params"), config.get("terminology")),
                            timeout_seconds=180,
                            metrics=metrics,
                        )
                    )
                    while not inference_task.done():
                        event_task = asyncio.create_task(pipeline.events.get()) if pipeline else None
                        waiting = {inference_task} | ({event_task} if event_task else set())
                        try:
                            done, _ = await asyncio.wait(waiting, timeout=15, return_when=asyncio.FIRST_COMPLETED)
                            if event_task and event_task in done:
                                event = event_task.result()
                                yield stream_event(
                                    event.pop("type"),
                                    progress=record.metadata["batch_progress"]["percent"],
                                    **event,
                                )
                            elif not done:
                                yield stream_event(
                                    "progress",
                                    progress=record.metadata["batch_progress"]["percent"],
                                    stage="本地模型正在转写 · AI 精修并行处理中" if pipeline else "本地模型正在转写",
                                )
                        finally:
                            if event_task and not event_task.done():
                                event_task.cancel()
                                await asyncio.gather(event_task, return_exceptions=True)
                    raw, language, seconds = inference_task.result()
                    inf = record.metadata["inference"]
                    if metrics.get("provider"):
                        inf["provider"] = metrics["provider"]
                    if metrics.get("fallback"):
                        inf["fallback"] = True
                        if metrics.get("primary_provider"):
                            inf["primary_provider"] = metrics["primary_provider"]
                        if metrics.get("fallback_error"):
                            inf["fallback_reason"] = metrics["fallback_error"]
                            inf["fallback_error"] = metrics["fallback_error"]
                    if metrics.get("config_snapshot"):
                        inf["config_snapshot"] = metrics["config_snapshot"]
                    inf["metrics"].update(
                        model=metrics.get("model") or inf["metrics"].get("model"),
                        dtype=metrics.get("dtype") or getattr(host.model_manager, "dtype", "bfloat16"),
                        device=metrics.get("device") or getattr(host.model_manager, "device", "Apple Silicon MLX"),
                    )
                    record.metadata["inference_attempts"][-1]["actual"] = inf
                    if has_repetitive_tail(raw):
                        if block_duration > 35:
                            raise RuntimeError("检测到异常重复输出")
                        raw = trim_repetitive_tail(raw)
                except Exception as exc:
                    if block_duration > 35 and ("超时" in str(exc) or "重复" in str(exc)):
                        first_half, second_half = bisect_audio_range(
                            audio, segment_start_sample, segment_end_sample
                        )
                        ranges.appendleft(second_half)
                        ranges.appendleft(first_half)
                        estimated_total += 1
                        yield stream_event(
                            "retry",
                            progress=10 + round(58 * segment_start_sample / max(1, len(audio))),
                            stage="片段耗时异常，已自动切成更短两段重试",
                            start=round(segment_start_sample / SAMPLE_RATE, 2),
                            end=round(segment_end_sample / SAMPLE_RATE, 2),
                        )
                        continue
                    raise
                next_segment_id = max([int(item.get("id", 0)) for item in record.segments] + [0]) + 1
                if not raw:
                    record.metadata["batch_progress"]["completed_seconds"] = round(
                        segment_end_sample / SAMPLE_RATE, 2
                    )
                    record.save_all()
                    continue
                segment = {
                    "id": next_segment_id,
                    "raw": raw,
                    "language": language,
                    "latency": seconds,
                    "metrics": metrics,
                    "duration": round(block_duration, 1),
                    "start": round(segment_start_sample / SAMPLE_RATE, 2),
                    "end": round(segment_end_sample / SAMPLE_RATE, 2),
                    "reason": "upload_vad_block",
                    "ai_pending": bool(config.get("ai_correction")) or config.get("translation", "off") != "off",
                }
                if segment["ai_pending"]:
                    segment["ai_requested"] = {
                        "correction": bool(config.get("ai_correction")),
                        "translation": str(config.get("translation", "off")),
                    }
                record.metadata["next_segment_id"] = next_segment_id + 1
                completed_seconds = segment_end_sample / SAMPLE_RATE
                asr_percent = 10 + round(58 * segment_end_sample / max(1, len(audio)))
                record.metadata["batch_progress"] = {
                    "stage": "asr",
                    "audio_duration": round(duration, 2),
                    "completed_seconds": round(completed_seconds, 2),
                    "percent": asr_percent,
                    "message": f"原始转写已完成 {format_clock(completed_seconds)} / {format_clock(duration)}",
                }
                record.upsert_segment(segment)
                yield stream_event(
                    "raw",
                    progress=asr_percent,
                    stage=(
                        f"原始转写 {format_clock(completed_seconds)} / {format_clock(duration)}"
                        f" · 约 {len(record.segments)}/{estimated_total} 段"
                    ),
                    segment=segment,
                )
                if pipeline:
                    await pipeline.submit(segment)
                    while not pipeline.events.empty():
                        event = pipeline.events.get_nowait()
                        yield stream_event(event.pop("type"), progress=asr_percent, **event)

            if inference_task and not inference_task.done():
                await asyncio.gather(inference_task, return_exceptions=True)
            if warmup:
                await asyncio.gather(warmup, return_exceptions=True)
            host.model_manager.active_jobs = max(0, host.model_manager.active_jobs - 1)
            asr_owned = False
            host.model_manager.schedule_unload()

            if pipeline:
                finish_task = asyncio.create_task(pipeline.finish())
                try:
                    while not finish_task.done():
                        try:
                            event = await asyncio.wait_for(pipeline.events.get(), timeout=1)
                            yield stream_event(event.pop("type"), progress=68, **event)
                        except asyncio.TimeoutError:
                            yield stream_event("progress", progress=68, stage="原始转写完成 · 等待剩余 AI 精修")
                    await finish_task
                    while not pipeline.events.empty():
                        event = pipeline.events.get_nowait()
                        yield stream_event(event.pop("type"), progress=68, **event)
                finally:
                    if not finish_task.done():
                        finish_task.cancel()
                        await asyncio.gather(finish_task, return_exceptions=True)

            if not record.segments:
                raise ValueError("没有从录音中识别到文字")

            if needs_ai:
                record.metadata["batch_progress"] = {
                    "stage": "global_ai",
                    "audio_duration": round(duration, 2),
                    "completed_seconds": round(duration, 2),
                    "percent": 70,
                    "message": "逐段修正完成，正在进行全局改写",
                }
                record.save_all()
                yield stream_event("progress", progress=70, stage="逐段修正完成，AI 正在全局改写")
                async for ai_event in host.global_rewrite_events(record, config):
                    if ai_event["type"] == "ai_global_part":
                        index = int(ai_event["index"])
                        count = max(1, int(ai_event["count"]))
                        progress = 70 + round(24 * int(ai_event.get("completed", index)) / count)
                        yield stream_event(
                            "ai_global_part",
                            progress=progress,
                            stage=f"全局改写 {index}/{count}",
                            part=ai_event["part"],
                            index=index,
                            count=count,
                        )
                    else:
                        yield stream_event(
                            "ai_global_complete",
                            progress=95,
                            stage="AI 全局改写完成",
                            global_rewrite=ai_event["global_rewrite"],
                        )
            else:
                for segment in record.segments:
                    segment["ai_pending"] = False
                record.save_all()

            record.metadata["processing_seconds"] = round(time.monotonic() - started_processing, 2)
            record.metadata["asr_seconds"] = round(
                sum(float(segment.get("latency", 0)) for segment in record.segments), 2
            )
            record.metadata["ai_warnings"] = sum(bool(s.get("ai_error")) for s in record.segments) + sum(
                bool(part.get("ai_error")) for part in record.metadata.get("ai_global_rewrite", {}).get("parts", [])
            )
            record.complete()
            yield stream_event(
                "complete",
                progress=100,
                stage="已保存 AAC 与转写",
                session=record.public(),
            )
        except asyncio.CancelledError:
            if record is not None and record.metadata.get("status") != "completed":
                record.metadata["status"] = "interrupted"
                record.metadata["error"] = "连接或服务关闭；可以从最后成功位置继续"
                progress = record.metadata.get("batch_progress")
                if isinstance(progress, dict):
                    progress["stage"] = "interrupted"
                    progress["message"] = record.metadata["error"]
                record.save_all()
            raise
        except Exception as exc:
            if record is not None and record.metadata.get("status") != "completed":
                record.metadata["status"] = "interrupted"
                record.metadata["error"] = str(exc)
                progress = record.metadata.get("batch_progress")
                if isinstance(progress, dict):
                    progress["stage"] = "interrupted"
                    progress["message"] = str(exc)
                record.save_all()
            yield stream_event(
                "error",
                progress=record.metadata.get("batch_progress", {}).get("percent", 0) if record else 0,
                message=str(exc),
            )
        finally:
            if pipeline:
                await pipeline.close()
            if inference_task and not inference_task.done():
                await asyncio.gather(inference_task, return_exceptions=True)
            if warmup:
                await asyncio.gather(warmup, return_exceptions=True)
            if asr_owned:
                host.model_manager.active_jobs = max(0, host.model_manager.active_jobs - 1)
                host.model_manager.schedule_unload()
            if record:
                host.running_batch_ids.discard(record.id)
            if temp_path is not None and not preserve_source:
                temp_path.unlink(missing_ok=True)

    for name, value in {
        "EphemeralFileResponse": EphemeralFileResponse,
        "stream_event": stream_event,
        "redacted_batch_config": redacted_batch_config,
        "update_recording": update_recording,
        "delete_recording": delete_recording,
        "_quiesce_discarded_recording": _quiesce_discarded_recording,
        "discard_recording": discard_recording,
        "discarded_recording_status": discarded_recording_status,
        "current_session": current_session,
        "get_recording": get_recording,
        "retry_segment_ai": retry_segment_ai,
        "download_recording": download_recording,
        "begin_recording_end": begin_recording_end,
        "prepare_course_resume": prepare_course_resume,
        "batch_transcription_stream": batch_transcription_stream,
    }.items():
        setattr(host, name, value)

    return router
