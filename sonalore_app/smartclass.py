"""Backwards-compatible shim for the NJUPT SmartClass provider plugin and generic audio extraction."""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import time

import httpx

from .providers.njupt_smartclass.provider import (
    CAS,
    CHECK_KEY,
    NJUPTSmartClassProvider,
    PORTAL,
    SERVICE,
    SMARTCLASS_IV,
    SMARTCLASS_KEY,
    STATE_DIR,
    LoginRequired,
    SavedAccounts,
    SmartClassClient,
    SmartClassError,
    VerificationRequired,
    connection_error,
    course_key,
    current_term,
    decrypt_platform,
    encrypt_cas,
    lesson_groups,
    media_url,
    parse_date,
    parse_index,
    portal_identity,
    private_json,
    term_dates,
    vga_track,
)


def _format_av_headers(item: dict) -> str:
    headers = item.get("headers")
    if isinstance(headers, dict) and headers:
        return "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    return f"Referer: {PORTAL}/\r\n"


def _resolve_item_url(item: dict, media_url_fn=None) -> str:
    url = str(item.get("url") or "")
    provider_id = item.get("provider_id")
    if provider_id and provider_id != "njupt_smartclass":
        return url
    if isinstance(item.get("headers"), dict) and "bilibili.com" in str(item["headers"].get("Referer", "")):
        return url
    return (media_url_fn or media_url)(url)


def extract_audio(
    sources: list[dict],
    destination: Path,
    progress=lambda *args: None,
    stop=None,
    sample_seconds: float | None = None,
    sample_offset: float = 0,
) -> list[dict]:
    from .course_codec import run_codec

    return run_codec(
        "extract",
        sources,
        destination=str(Path(destination).resolve()),
        progress=progress,
        stop=stop,
        sample_seconds=sample_seconds,
        sample_offset=sample_offset,
    )


def _extract_audio_inline(
    sources: list[dict],
    destination: Path,
    progress=lambda *args: None,
    stop=None,
    sample_seconds: float | None = None,
    sample_offset: float = 0,
) -> list[dict]:
    """Decode only audio, joining source periods into one continuous lossless FLAC."""
    import av

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".partial.flac")
    manifest, total_samples = [], 0
    try:
        with av.open(str(temporary), "w", format="flac") as output:
            encoder = output.add_stream("flac", rate=16000)
            encoder.layout = "mono"
            for index, item in enumerate(sources):
                if stop and stop.is_set():
                    raise SmartClassError("任务已停止；已完成的转写可继续")
                url = _resolve_item_url(item)
                source_start = total_samples
                with av.open(
                    url,
                    options={
                        "rw_timeout": "20000000",
                        "user_agent": "Mozilla/5.0",
                        "protocol_whitelist": "https,tls,tcp",
                        "headers": _format_av_headers(item),
                    },
                ) as source:
                    stream = next(iter(source.streams.audio), None)
                    if stream is None:
                        raise SmartClassError("video1 中没有音轨")
                    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
                    available = (
                        float(stream.duration * stream.time_base)
                        if stream.duration
                        else float(item["duration"])
                    )
                    if not sample_seconds and available < float(item["duration"]) * 0.95:
                        raise SmartClassError("video1 音轨短于课次时长，请等待平台处理完成后重试")
                    offset = max(0, sample_offset) if sample_seconds else 0
                    limit = min(max(0, available - offset), sample_seconds) if sample_seconds else available
                    target_pts = (stream.start_time or 0) + int(offset / stream.time_base)
                    if offset:
                        source.seek(target_pts, stream=stream)
                    last_notice = 0

                    def encode(frame):
                        nonlocal total_samples
                        frame.pts = total_samples
                        frame.time_base = Fraction(1, 16000)
                        total_samples += frame.samples
                        for packet in encoder.encode(frame):
                            output.mux(packet)

                    for frame in source.decode(stream):
                        if stop and stop.is_set():
                            raise SmartClassError("任务已停止；已完成的转写可继续")
                        if offset and frame.pts is not None and frame.pts < target_pts:
                            continue
                        for converted in resampler.resample(frame):
                            encode(converted)
                        seconds = (total_samples - source_start) / 16000
                        if time.monotonic() - last_notice >= 1:
                            progress(index, seconds, limit)
                            last_notice = time.monotonic()
                        if sample_seconds and seconds >= sample_seconds:
                            break
                    for frame in resampler.resample(None):
                        encode(frame)
                    actual = (total_samples - source_start) / 16000
                    if actual < max(0.2, limit * 0.97):
                        raise SmartClassError("音频未完整下载，请重试当前课次")
                    manifest.append(
                        {
                            "video_id": item["video_id"],
                            "segment_id": item["segment_id"],
                            "offset_seconds": source_start / 16000,
                            "duration_seconds": actual,
                            "source_title": item["title"],
                            "source_start": item["start"],
                            "source_offset_seconds": offset,
                        }
                    )
            for packet in encoder.encode(None):
                output.mux(packet)
        if total_samples < 3200:
            raise SmartClassError("回放没有有效音频")
        temporary.replace(destination)
        return manifest
    except SmartClassError:
        raise
    except Exception:
        raise SmartClassError("音频读取失败，媒体可能尚未就绪或网络中断，请重试") from None
    finally:
        temporary.unlink(missing_ok=True)


__all__ = [
    "CAS",
    "CHECK_KEY",
    "LoginRequired",
    "NJUPTSmartClassProvider",
    "PORTAL",
    "SERVICE",
    "SMARTCLASS_IV",
    "SMARTCLASS_KEY",
    "STATE_DIR",
    "SavedAccounts",
    "SmartClassClient",
    "SmartClassError",
    "VerificationRequired",
    "_extract_audio_inline",
    "connection_error",
    "course_key",
    "current_term",
    "decrypt_platform",
    "encrypt_cas",
    "extract_audio",
    "httpx",
    "lesson_groups",
    "media_url",
    "parse_date",
    "parse_index",
    "portal_identity",
    "private_json",
    "term_dates",
    "time",
    "vga_track",
]
