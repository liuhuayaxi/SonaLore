"""Backwards-compatible shim for NJUPT SmartClass pending-lesson rules."""
from __future__ import annotations

from .providers.njupt_smartclass.pending_rules import (
    DEFAULT_RULES,
    LIST_KEYS,
    RULES_PATH,
    STATE_DIR,
    TZ,
    classify,
    clean_rules,
    course_excluded,
    ensure_rules_file,
    load_rules,
    local_recording_keys,
    norm_name,
    pending_item,
    rule_hides,
    save_rules,
    split_pending,
)

__all__ = [
    "DEFAULT_RULES",
    "LIST_KEYS",
    "RULES_PATH",
    "STATE_DIR",
    "TZ",
    "classify",
    "clean_rules",
    "course_excluded",
    "ensure_rules_file",
    "load_rules",
    "local_recording_keys",
    "norm_name",
    "pending_item",
    "rule_hides",
    "save_rules",
    "split_pending",
]
