"""Pending-lesson rules for the NJUPT SmartClass provider plugin.

Rules live in <private data root>/smartclass/import-rules.json (seeded with defaults).
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ...paths import PRIVATE_ROOT
from ..base import private_json

STATE_DIR = PRIVATE_ROOT / "smartclass"
TZ = ZoneInfo("Asia/Shanghai")
RULES_PATH = STATE_DIR / "import-rules.json"
DEFAULT_RULES = {
    "exclude_course_names": [
        "习近平新时代中国特色社会主义思想概论",
        "毛泽东思想和中国特色社会主义理论体系概论",
        "就业指导",
    ],
    "exclude_course_keys": ["replays:950b05c5fefb1407d701"],
    # Matching lessons are hidden when weekday/start match and (date-anchor).days % every_days == 0.
    "lesson_rules": [
        {
            "course_name": "微型计算机原理与接口技术",
            "weekday": 3,
            "start": "15:35",
            "anchor": "2026-10-29",
            "every_days": 14,
        }
    ],
    "hidden_groups": [],
    "hidden_courses": [],
}
LIST_KEYS = {"exclude_course_names", "exclude_course_keys", "hidden_groups", "hidden_courses"}


def _rules_path() -> Path:
    shim = sys.modules.get("sonalore_app.smartclass_pending")
    if shim is not None and hasattr(shim, "RULES_PATH"):
        return Path(getattr(shim, "RULES_PATH"))
    return RULES_PATH


def clean_rules(data):
    """Validate/normalise a rules document; raises ValueError on bad shapes."""
    if not isinstance(data, dict):
        raise ValueError("规则必须是对象")
    rules = {}
    for key in LIST_KEYS:
        value = data.get(key, DEFAULT_RULES[key] if key.startswith("exclude") else [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError(f"{key} 必须是字符串列表")
        rules[key] = list(dict.fromkeys(v.strip() for v in value if v.strip()))
    lessons = data.get("lesson_rules", DEFAULT_RULES["lesson_rules"])
    if not isinstance(lessons, list):
        raise ValueError("lesson_rules 必须是列表")
    rules["lesson_rules"] = []
    for rule in lessons:
        try:
            date.fromisoformat(rule["anchor"])
            if (
                not re.fullmatch(r"\d\d:\d\d", rule["start"])
                or not 0 <= int(rule["weekday"]) <= 6
                or int(rule["every_days"]) < 1
            ):
                raise ValueError
            rules["lesson_rules"].append(
                {
                    "course_name": str(rule["course_name"]),
                    "weekday": int(rule["weekday"]),
                    "start": rule["start"],
                    "anchor": rule["anchor"],
                    "every_days": int(rule["every_days"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            raise ValueError("lesson_rules 格式不正确") from None
    return rules


def load_rules():
    path = _rules_path()
    try:
        return clean_rules(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return clean_rules({})


def save_rules(data):
    rules = clean_rules(data)
    private_json(_rules_path(), rules)
    return rules


def ensure_rules_file():
    path = _rules_path()
    if not path.exists():
        save_rules({})


def norm_name(text):
    text = re.sub(r"[（(].*?[）)]", "", text or "")
    return re.sub(r"(?:双语|[ABC])$", "", text.replace(" ", ""))


def course_excluded(course, rules):
    return (
        course.get("key") in rules["exclude_course_keys"]
        or course.get("CourseName") in rules["exclude_course_names"]
    )


def rule_hides(group, rules):
    day = date.fromisoformat(group["date"])
    for rule in rules["lesson_rules"]:
        if (
            norm_name(rule["course_name"]) == norm_name(group["course_name"])
            and day.weekday() == rule["weekday"]
            and group["start"][11:16] == rule["start"]
            and (day - date.fromisoformat(rule["anchor"])).days % rule["every_days"] == 0
        ):
            return True
    return False


def local_recording_keys(records):
    """{(normalised category, date)} for recordings already in the library."""
    keys = set()
    for record in records:
        meta = getattr(record, "metadata", record) or {}
        when = str(
            (meta.get("course_time") or {}).get("start")
            or meta.get("recorded_at")
            or meta.get("started_at")
            or ""
        )[:10]
        if meta.get("category") and when:
            keys.add((norm_name(meta["category"]), when))
    return keys


def classify(group, rules, local_keys):
    """Return None when the lesson should be listed, else the hidden reason."""
    if group["id"] in rules["hidden_groups"]:
        return "user_lesson"
    if group["course_key"] in rules["hidden_courses"]:
        return "user_course"
    if rule_hides(group, rules):
        return "rule"
    if (norm_name(group["course_name"]), group["date"]) in local_keys:
        return "local_recording"
    return None


def pending_item(group, reason=None):
    item = {
        k: group[k]
        for k in (
            "course_key",
            "course_name",
            "teacher",
            "date",
            "start",
            "stop",
            "title",
            "periods",
            "duration",
        )
    }
    item["group_id"] = group["id"]
    if reason:
        item["hidden_reason"] = reason
    return item


def split_pending(groups, days, rules, local_keys, now=None):
    """Lessons with import_status 'new', ended, within the last `days` days (today inclusive)."""
    now = now or datetime.now(TZ)
    today = now.astimezone(TZ).date()
    first = (today - timedelta(days=max(days, 1) - 1)).isoformat()
    naive_now = now.astimezone(TZ).replace(tzinfo=None)
    items, hidden = [], []
    for group in groups:
        state = group.get("import_status")
        state = state.get("state") if isinstance(state, dict) else state
        if state != "new" or group["date"] < first or group["date"] > today.isoformat():
            continue
        if datetime.fromisoformat(group["stop"]) > naive_now:
            continue
        reason = classify(group, rules, local_keys)
        (hidden if reason else items).append(pending_item(group, reason))
    key = lambda i: i["start"]
    return sorted(items, key=key, reverse=True), sorted(hidden, key=key, reverse=True)
