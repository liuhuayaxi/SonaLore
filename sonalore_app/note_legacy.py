"""Tolerate records written while notes were still exported to PDF and reviewed.

The per-note PDF export and the page-by-page review were removed; the
Markdown note is the only output. Old session.json files may still carry the
PDF/review markers or a summary job paused at the removed ``pdf`` stage. They
are cleaned in memory when a record is loaded (and persisted with the next
save). Files on disk (``.review-notes/<id>/pdf`` etc.) are never deleted.
"""
from __future__ import annotations

from typing import Any

LEGACY_NOTE_PDF_FIELDS = frozenset({
    'pdf_ready', 'pdf_sha256', 'pdf_status', 'pdf_error',
    'review_enabled', 'review_policy', 'review_status', 'review_warning',
})


def without_pdf_fields(note: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in note.items() if key not in LEGACY_NOTE_PDF_FIELDS}


def normalize_legacy_note_pdf(metadata: dict[str, Any]) -> bool:
    """Drop stale PDF/review markers; a job stopped at the PDF stage is complete."""
    changed = False
    for key in ('ai_note_summary', 'ai_note_proposal'):
        value = metadata.get(key)
        if isinstance(value, dict) and LEGACY_NOTE_PDF_FIELDS.intersection(value):
            metadata[key] = without_pdf_fields(value)
            changed = True
    job = metadata.get('summary_job')
    if isinstance(job, dict) and job.get('resume_stage') == 'pdf':
        # The Markdown body was saved before the PDF stage ever started; only
        # the export/review was pending. Nothing is left to resume.
        job['resume_stage'] = ''
        note = metadata.get('ai_note_summary')
        if isinstance(note, dict) and str(note.get('summary') or '').strip():
            job.update(status='completed', error='', error_kind='', retry_in_seconds=0)
        changed = True
    return changed
