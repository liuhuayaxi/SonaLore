"""补录：为手动上传的录音显式指定课程与上课时间（供 scripts/sonalore.py add-audio 使用）。"""
from __future__ import annotations

from datetime import datetime, timedelta


def _moment(value, label):
    try:
        moment = datetime.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(f'{label}不是有效的 ISO 时间') from exc
    if moment.tzinfo is None:
        raise ValueError(f'{label}需要带时区，例如 2026-11-27T08:00:00+08:00')
    return moment


def validated_course_time(config):
    """Return a normalized course_time for an explicit manual backfill, else None."""
    if not isinstance(config, dict) or config.get('manual_course') is not True:
        return None
    raw = config.get('course_time')
    if not isinstance(raw, dict):
        raise ValueError('补录需要 course_time {start, end}')
    start, end = _moment(raw.get('start'), '开始时间'), _moment(raw.get('end'), '结束时间')
    if end <= start or end - start > timedelta(hours=6):
        raise ValueError('结束时间必须晚于开始时间，且课次不超过 6 小时')
    return {'start': start.isoformat(timespec='seconds'), 'end': end.isoformat(timespec='seconds')}


def course_time_for_upload(config, filename):
    if str(filename).startswith('smartclass_'):
        return config.get('course_time')
    return validated_course_time(config)


def check_manual_upload(config, categories, records):
    """Validate a manual backfill before accepting it; refuse overlapping existing sessions."""
    course_time = validated_course_time(config)
    if course_time is None:
        return None
    category = str(config.get('category') or '').strip()
    if category not in set(categories):
        raise ValueError(f'课程“{category}”不存在，请使用资料库中已有的课程名')
    start, end = _moment(course_time['start'], ''), _moment(course_time['end'], '')
    for item in records:
        if item.get('category') != category:
            continue
        stamp = (item.get('course_time') or {}).get('start') or item.get('recorded_at')
        try:
            other = _moment(stamp, '')
        except ValueError:
            continue
        if other.date() == start.date() and abs(other - start) < timedelta(minutes=30):
            raise FileExistsError(f'已存在同一课次的记录 {item.get("id")}（{stamp}），拒绝覆盖')
    return course_time
