"""Provider-agnostic Direct Video Content Extraction (VGA-mode) pipeline.

Extracts stable lecture slides from local or remote video segments, filters out
desktop/player clutter, optionally aligns external subtitles or audio emphasis,
imports the slide deck PDF into CourseFiles, triggers MinerU OCR to produce an
AI-friendly searchable PDF, and can create a transcript-free RecordingRecord
with an Illustrated Markdown Note without requiring audio ASR transcription.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime
import json
import logging
from pathlib import Path
import re
import tempfile
from threading import Event
from typing import Any, Callable
import uuid

from .course_files import CourseFiles
from .course_replay import archive_source_metadata
from .durable import atomic_json
from .parallel_media import MediaStreamError, parallel_media
from .paths import PRIVATE_ROOT
from .storage import RecordingRecord, app_settings, local_now, recording_path, safe_component
from .library_layout import shared

EXTRACTION_MODES = ("slides_pdf_only", "slides_ocr_pdf", "direct_note")
TRANSCRIPT_MODES = ("none", "subtitles", "asr")


def video_path_component(value: str, fallback: str) -> str:
    """Keep provider titles portable when they become folder or PDF names."""
    name = safe_component(re.sub(r'[\\<>"|?*]', '-', value), fallback)
    if re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]', name.split('.')[0].rstrip(), re.I):
        return '_' + name[:79]
    return name


@dataclass
class VideoSegmentInput:
    """Single video segment (local file path or remote HTTP/HTTPS stream URL)."""

    source: str | Path
    headers: dict[str, str] = field(default_factory=dict)
    duration_sec: float | None = None
    segment_id: str | int | None = None

    @classmethod
    def from_any(cls, value: VideoSegmentInput | dict[str, Any] | str | Path) -> VideoSegmentInput:
        if isinstance(value, cls):
            return value
        if isinstance(value, (str, Path)):
            return cls(source=value)
        if isinstance(value, dict):
            source = value.get("source") or value.get("url") or value.get("path")
            if not source:
                raise ValueError("视频分段缺少 source 或 url")
            raw_duration = value.get("duration_sec", value.get("duration"))
            duration = float(raw_duration) if isinstance(raw_duration, (int, float)) and raw_duration > 0 else None
            headers = dict(value.get("headers") or {})
            return cls(
                source=source,
                headers=headers,
                duration_sec=duration,
                segment_id=value.get("segment_id"),
            )
        raise TypeError(f"Unsupported video segment input: {type(value)!r}")


@dataclass
class VideoContentJobSpec:
    """Specification for a reusable direct-video content extraction job."""

    provider_id: str = "local"
    category: str = "未分类"
    title: str = "课堂"
    video_segments: list[VideoSegmentInput] = field(default_factory=list)
    extraction_mode: str = "slides_pdf_only"
    filter_enabled: bool = True
    keep_homework: bool = True
    emphasis_enabled: bool = True
    transcript_mode: str = "none"
    external_transcript: list[dict[str, Any]] | dict[str, Any] | str | Path | None = None
    audio_source: str | Path | None = None
    recording_id: str | None = None
    course_time: dict[str, str] | None = None
    source_metadata: dict[str, Any] = field(default_factory=dict)
    note_config: dict[str, Any] = field(default_factory=dict)
    create_record: bool = False

    def __post_init__(self) -> None:
        if self.extraction_mode not in EXTRACTION_MODES:
            raise ValueError(f"无效的视频内容提取模式：{self.extraction_mode}")
        if self.transcript_mode not in TRANSCRIPT_MODES:
            raise ValueError(f"无效的字幕/转写模式：{self.transcript_mode}")
        self.video_segments = [VideoSegmentInput.from_any(seg) for seg in self.video_segments]


@dataclass
class VideoContentResult:
    """Artifacts produced by a completed VideoContentPipeline execution."""

    asset_id: str
    asset_name: str
    duplicate: bool
    pages: int
    manifest: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    recording_id: str | None = None
    record_directory: str | None = None
    conversion_started: bool = False
    note_generated: bool = False


def extract_multi_segment_slides(
    segments: list[VideoSegmentInput | dict[str, Any] | str | Path],
    stop: Event | None = None,
    *,
    audio_durations: dict[Any, float] | None = None,
    deduplicate: bool = False,
    progress: Callable[[float, float], None] | None = None,
):
    """Decode one or more video segments sequentially and offset slide timestamps."""
    from .vga_slides import extract_slides

    stop = stop or Event()
    normalized = [VideoSegmentInput.from_any(item) for item in segments]
    if not normalized:
        raise ValueError("未提供任何视频分段")

    audio_durations = audio_durations or {}
    total_expected = sum(
        float(audio_durations.get(seg.segment_id) or seg.duration_sec or 0.0)
        for seg in normalized
    )
    slides = []
    offset = 0.0

    for seg in normalized:
        if stop.is_set():
            raise MediaStreamError("视频课件提取已暂停")
        source_str = str(seg.source)

        def seg_progress(elapsed: float, seg_total: float) -> None:
            if progress is not None:
                denom = total_expected if total_expected > 0 else seg_total
                progress(offset + float(elapsed), denom)

        if source_str.startswith("https://"):
            with parallel_media(source_str, stop, headers=seg.headers) as media:
                captured = extract_slides(
                    media,
                    deduplicate=deduplicate,
                    cancel=stop.is_set,
                    progress=seg_progress if progress else None,
                )
        else:
            captured = extract_slides(
                seg.source,
                deduplicate=deduplicate,
                cancel=stop.is_set,
                progress=seg_progress if progress else None,
            )

        for slide in captured:
            shifted_occ = [
                {
                    **occ,
                    "index": len(slides) + 1,
                    "start_sec": offset + occ["start_sec"],
                    "end_sec": offset + occ["end_sec"],
                    "captured_sec": offset + occ["captured_sec"],
                }
                for occ in (slide.occurrences or [])
            ]
            slides.append(
                replace(
                    slide,
                    index=len(slides) + 1,
                    start_sec=offset + slide.start_sec,
                    end_sec=offset + slide.end_sec,
                    captured_sec=offset + slide.captured_sec,
                    occurrences=shifted_occ,
                )
            )

        seg_dur = audio_durations.get(seg.segment_id)
        if not isinstance(seg_dur, (int, float)) or seg_dur <= 0:
            seg_dur = seg.duration_sec
        if not isinstance(seg_dur, (int, float)) or seg_dur <= 0:
            seg_dur = max((s.end_sec for s in captured), default=0.0)
        offset += float(seg_dur)

    return slides


def format_record_segments(raw_transcript: Any) -> list[dict[str, Any]]:
    """Convert normalized emphasis segments into RecordingRecord segment dicts."""
    if raw_transcript is None or raw_transcript == "":
        return []
    from .vga_emphasis import load_transcript

    normalized = load_transcript(raw_transcript)
    return [
        {
            "id": index,
            "start": float(seg["start"]),
            "end": float(seg["end"]),
            "raw": str(seg["raw"]),
            "corrected": str(seg["raw"]),
        }
        for index, seg in enumerate(normalized, 1)
    ]


def create_or_update_direct_video_record(
    spec: VideoContentJobSpec,
    asset_id: str,
    *,
    settings: Any = None,
    recording_store: Any = None,
    duration_sec: float = 0.0,
) -> RecordingRecord:
    """Create or update a completed RecordingRecord backed by extracted video courseware without ASR."""
    settings = settings or app_settings
    existing: RecordingRecord | None = None
    if spec.recording_id and recording_store is not None and hasattr(recording_store, "find"):
        existing = recording_store.find(spec.recording_id)

    formatted_segments = format_record_segments(spec.external_transcript)
    transcript_policy = "subtitles" if formatted_segments else "empty"

    if existing is not None:
        record = existing
        local_ids = [
            x for x in (record.metadata.get("review_material_ids") or [])
            if isinstance(x, str) and x
        ]
        record.metadata["review_material_ids"] = list(dict.fromkeys([*local_ids, asset_id]))
        record.metadata.setdefault(
            "review_material_selection",
            {"source": "video_direct", "provider_id": spec.provider_id, "updated_at": local_now()},
        )
        if not record.segments and formatted_segments:
            record.segments = formatted_segments
        record.metadata["material_only_note"] = {
            **(record.metadata.get("material_only_note") or {}),
            "transcript_policy": "empty" if not record.segments else "subtitles",
            "source": spec.provider_id,
            "asr_status": "skipped_direct_video",
            "status": "completed",
            "updated_at": local_now(),
        }
        if record.metadata.get("status") in {"processing", "interrupted", "failed", "queued", None}:
            record.metadata["status"] = "completed"
        record.metadata["updated_at"] = local_now()
        source_manifest = {
            "provider_id": spec.provider_id,
            "extraction_mode": spec.extraction_mode,
            "transcript_mode": spec.transcript_mode,
            "title": record.metadata.get("title") or spec.title,
            "category": record.metadata.get("category") or spec.category,
            "vga_asset_id": asset_id,
            **spec.source_metadata,
        }
        atomic_json(record.directory / "课程来源.json", archive_source_metadata(source_manifest))
        record.save_all()
        return record

    started = datetime.now().astimezone()
    session_id = spec.recording_id or f"video-{started:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    clean_title = str(spec.title or "").strip() or "视频课堂"
    clean_category = safe_component(spec.category, "未分类")
    storage_root = Path(settings.storage_root)
    recorded_at = (spec.course_time or {}).get("start") or started.isoformat(timespec="seconds")
    ended_at = (spec.course_time or {}).get("end") or started.isoformat(timespec="seconds")

    if shared(settings):
        directory = recording_path(
            storage_root,
            clean_category,
            {"id": session_id, "started_at": started.isoformat(), "recorded_at": recorded_at},
        )
    else:
        directory = storage_root / clean_category / f"{video_path_component(clean_title, '视频课堂')}__{session_id}"

    directory.mkdir(parents=True, exist_ok=True)
    metadata: dict[str, Any] = {
        "id": session_id,
        "title": clean_title,
        "category": clean_category,
        "kind": "upload",
        "status": "completed",
        "source_filename": f"{spec.provider_id}_{session_id}.mp4",
        "started_at": started.isoformat(timespec="seconds"),
        "recorded_at": recorded_at,
        "updated_at": started.isoformat(timespec="seconds"),
        "ended_at": ended_at,
        "sample_rate": 16000,
        "sample_count": int(max(0.0, float(duration_sec)) * 16000),
        "next_segment_id": len(formatted_segments) + 1,
        "audio_filename": "recording.aac",
        "review_material_ids": [asset_id],
        "review_material_selection": {
            "source": "video_direct",
            "provider_id": spec.provider_id,
            "updated_at": local_now(),
        },
        "material_only_note": {
            "transcript_policy": transcript_policy,
            "source": spec.provider_id,
            "asr_status": "skipped_direct_video",
            "status": "completed",
            "updated_at": local_now(),
        },
        "segments": formatted_segments,
    }
    if spec.course_time:
        metadata["course_time"] = dict(spec.course_time)

    record = RecordingRecord(directory, metadata)
    source_manifest = {
        "provider_id": spec.provider_id,
        "extraction_mode": spec.extraction_mode,
        "transcript_mode": spec.transcript_mode,
        "title": clean_title,
        "category": clean_category,
        "vga_asset_id": asset_id,
        **spec.source_metadata,
    }
    atomic_json(directory / "课程来源.json", archive_source_metadata(source_manifest))
    record.save_all()
    if recording_store is not None and hasattr(recording_store, "refresh"):
        try:
            recording_store.refresh(mark_interrupted=False)
        except Exception:
            logging.exception("Failed to refresh recording store after creating direct video record")
    return record


async def generate_direct_video_note(
    record: RecordingRecord,
    asset_id: str,
    *,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a material-only or subtitle-assisted Illustrated Note for a direct video record."""
    from .fast_note import generate_fast

    merged_config = {
        "_note_material_coverage": "selected_files",
        **(config or {}),
    }
    if asset_id not in record.metadata.get("review_material_ids", []):
        record.metadata.setdefault("review_material_ids", []).append(asset_id)
    note = await generate_fast(record, merged_config)
    if not record.segments:
        note["source"] = "course_material_only"
    record.metadata["ai_note_summary"] = note
    record.metadata["summary_job"] = {
        "status": "completed",
        "stage": "已完成视频课件笔记整理",
        "progress": 100,
        "updated_at": local_now(),
    }
    markdown = str(note.get("summary") or "")
    if markdown:
        record.notes_path.write_text(markdown, encoding="utf-8")
        record.ai_summary_path.write_text(markdown, encoding="utf-8")
    record.complete_material_only_note()
    record.save_all()
    return note


class VideoContentPipeline:
    """Reusable pipeline executing direct video slide extraction, MinerU OCR, and note generation."""

    def __init__(
        self,
        store: CourseFiles | None = None,
        *,
        manifest_root: Path | None = None,
        recording_store: Any = None,
        convert_callback: Callable[[str, str], Any] | None = None,
        note_callback: Callable[[RecordingRecord, str, VideoContentJobSpec], Any] | None = None,
    ) -> None:
        self.store = store or CourseFiles(app_settings)
        self.manifest_root = Path(manifest_root) if manifest_root is not None else PRIVATE_ROOT / "vga-slides"
        self.recording_store = recording_store
        self.convert_callback = convert_callback
        self.note_callback = note_callback

    async def run(
        self,
        spec: VideoContentJobSpec,
        *,
        stop: Event | None = None,
        lock: asyncio.Lock | None = None,
        audio_durations: dict[Any, float] | None = None,
        progress: Callable[[int, str], None] | None = None,
        slide_progress: Callable[[float, float], None] | None = None,
        run_note_inline: bool = False,
    ) -> VideoContentResult:
        from .vga_emphasis import apply_emphasis
        from .vga_filter import filter_slides, write_filtered_pdf

        stop = stop or Event()
        loop = asyncio.get_running_loop()

        def notify(percent: int, stage: str) -> None:
            if progress is not None and not stop.is_set():
                progress(percent, stage)

        def extract_and_filter():
            dedup_in_slides = not spec.filter_enabled and len(spec.video_segments) == 1
            if len(spec.video_segments) == 1 and not str(spec.video_segments[0].source).startswith("https://"):
                from .vga_slides import extract_slides
                slides = extract_slides(
                    spec.video_segments[0].source,
                    cancel=stop.is_set,
                    deduplicate=dedup_in_slides,
                    progress=(
                        lambda elapsed, total: loop.call_soon_threadsafe(slide_progress, elapsed, total)
                    ) if slide_progress else None,
                )
            else:
                slides = extract_multi_segment_slides(
                    spec.video_segments,
                    stop,
                    audio_durations=audio_durations,
                    deduplicate=dedup_in_slides,
                    progress=(
                        lambda elapsed, total: loop.call_soon_threadsafe(slide_progress, elapsed, total)
                    ) if slide_progress else None,
                )
            if not slides:
                raise ValueError("未找到稳定课件画面，请检查录屏内容或使用更长的视频")
            return filter_slides(
                slides,
                enabled=spec.filter_enabled,
                keep_homework=spec.keep_homework,
                cancel=stop.is_set,
            )

        worker: asyncio.Task | None = None
        with tempfile.TemporaryDirectory(prefix="sonalore-video-pipeline-") as raw:
            output_pdf = Path(raw) / "slides.pdf"
            notify(5, "正在读取视频画面并提取稳定课件页")
            worker = asyncio.create_task(asyncio.to_thread(extract_and_filter))
            try:
                filtered = await asyncio.shield(worker)
            except asyncio.CancelledError:
                stop.set()
                await asyncio.gather(worker, return_exceptions=True)
                raise

            use_emphasis = bool(spec.emphasis_enabled) and spec.transcript_mode != "none"
            primary_video = (
                str(spec.video_segments[0].source)
                if spec.video_segments and not str(spec.video_segments[0].source).startswith("https://")
                else None
            )
            if use_emphasis:
                notify(85, "正在匹配字幕或录音重点")
                await apply_emphasis(
                    filtered,
                    primary_video,
                    audio=spec.audio_source,
                    transcript=spec.external_transcript,
                    enabled=True,
                    category=spec.category,
                    cancel=stop.is_set,
                    progress=lambda stg: notify(88, f"正在根据录音标记重点：{stg}"),
                )
            if spec.recording_id and not getattr(filtered, "recording_id", None):
                filtered.recording_id = spec.recording_id

            notify(92, "正在合成结构化 PDF 课件")
            worker = asyncio.create_task(
                asyncio.to_thread(write_filtered_pdf, filtered, output_pdf, cancel=stop.is_set)
            )
            try:
                manifest = await asyncio.shield(worker)
            except asyncio.CancelledError:
                stop.set()
                await asyncio.gather(worker, return_exceptions=True)
                raise

            if stop.is_set():
                raise MediaStreamError("已取消，未导入课件")

            clean_name = video_path_component(spec.title, "录屏")
            if not clean_name.endswith("(VGA课件).pdf"):
                if clean_name.lower().endswith(".pdf"):
                    clean_name = clean_name[:-4] + "(VGA课件).pdf"
                else:
                    clean_name = clean_name + "(VGA课件).pdf"

            async def _import():
                notify(95, "正在保存课件到课程资料库")
                settings = self.store.settings
                if spec.category not in settings.categories:
                    root = Path(settings.storage_root).resolve()
                    folder = root / spec.category
                    if folder.is_symlink() or folder.resolve() != folder or folder.parent != root:
                        raise ValueError("课程目录必须在资料库内")
                    settings.add_category(spec.category)
                item, duplicate = self.store.import_file(
                    spec.category, output_pdf, clean_name, "课件", replace_same_name=True
                )
                return item, duplicate

            if lock is not None:
                async with lock:
                    item, duplicate = await _import()
            else:
                item, duplicate = await _import()

            asset_id = item["id"]
            record_id = manifest.get("recording_id") or spec.recording_id
            record_dir: str | None = None
            conversion_started = False
            note_generated = False

            if spec.extraction_mode in ("slides_ocr_pdf", "direct_note"):
                if self.convert_callback is not None:
                    notify(97, "正在启动 MinerU 课件文字识别")
                    res = self.convert_callback(spec.category, asset_id)
                    if asyncio.iscoroutine(res):
                        await res
                    conversion_started = True

            if spec.extraction_mode == "direct_note" or spec.create_record:
                notify(98, "正在创建视频课程记录并准备图文笔记")
                max_end = max(
                    (float(p.get("end_sec") or 0.0) for p in manifest.get("pages", [])),
                    default=0.0,
                )
                record = create_or_update_direct_video_record(
                    spec,
                    asset_id,
                    settings=self.store.settings,
                    recording_store=self.recording_store,
                    duration_sec=max_end,
                )
                record_id = record.id
                record_dir = str(record.directory)
                manifest["recording_id"] = record_id
            if spec.extraction_mode == "direct_note":
                if self.note_callback is not None:
                    res = self.note_callback(record, asset_id, spec)
                    if asyncio.iscoroutine(res):
                        await res
                    note_generated = True
                elif run_note_inline:
                    await generate_direct_video_note(record, asset_id, config=spec.note_config)
                    note_generated = True

            try:
                self.manifest_root.mkdir(parents=True, exist_ok=True)
                atomic_json(self.manifest_root / f"{asset_id}.json", manifest)
            except OSError:
                logging.exception("Cannot save VGA timestamp manifest")

            notify(100, "课件已保存，可用于笔记与复习")
            return VideoContentResult(
                asset_id=asset_id,
                asset_name=item.get("name", clean_name),
                duplicate=duplicate,
                pages=len(manifest.get("pages", [])),
                manifest=manifest,
                warnings=list(getattr(filtered, "warnings", []) or []),
                recording_id=record_id,
                record_directory=record_dir,
                conversion_started=conversion_started,
                note_generated=note_generated,
            )
