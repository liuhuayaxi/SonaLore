"""Shared helpers for the Markdown note pipeline (fast_note).

The note package lives in ``.review-notes/<id>/`` (historical folder name; it
holds task.json, materials.json, images.json, assets/ and note.md and is read
by IdeaShell push, SharingNotes, chapters and section pages).
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re

from .ai import provider_for_mode
from .durable import atomic_json
from .note_content import clock
from .storage import local_now


def note_runtime_config(config):
    """Keep note identity/model stable; wait for completion unless cancelled."""
    result=copy.deepcopy(config)
    provider=provider_for_mode(result.get('ai',{}),'summary')
    if provider.get('transport')=='agy_cli':
        result.setdefault('ai',{})['summary_provider']={**provider,'cli_timeout_seconds':0}
    return result


def body_hash(note):return hashlib.sha256(str((note or {}).get('summary','')).encode()).hexdigest()


def timestamp_references(markdown, blocks):
    """Resolve every transcript citation to `[课堂 S4 · 01:02–01:40](#source-4)`.
    The writer sees blocks labelled "S4", so it may cite `#source-S4` or group
    several blocks in one link (`[课堂 S2-S3, S7](#source-S2)`); each block or
    range becomes its own timed link instead of keeping only the first id."""
    def link(first, last):
        # A block id past the transcript is a writer slip: drop it rather than
        # leave reader-facing meta text; a range running past the end is clamped.
        last = min(last, len(blocks))
        if not (1 <= first <= last):
            return ''
        label = f'S{first}' if first == last else f'S{first}–S{last}'
        return f'[课堂 {label} · {clock(blocks[first-1]["start"])}–{clock(blocks[last-1]["end"])}](#source-{first})'
    def replace(match):
        label = match[1].split('·')[0]
        spans = re.findall(r'S(\d+)(?:\s*[-–~至]\s*S?(\d+))?', label)
        if not spans:
            spans = re.findall(r'S?(\d+)(?:\s*[-–~至]\s*S?(\d+))?', match[2])
        return '、'.join(x for x in (link(int(a), int(b or a)) for a, b in spans) if x)
    markdown = re.sub(r'[、 ]?（转写来源待核对）', '', markdown)
    # Anchors may be #source-4, #source-S4, or a writer-copied range #source-S23-S24.
    markdown = re.sub(
        r'\[(?:课堂|原文)?\s*([^\]]*)\]\(#source-((?:S?\d+)(?:\s*[-–~至]\s*S?\d+)?)\)',
        replace, markdown)
    return re.sub(r'、(?=[ \t]*(?:\||$))', '', markdown, flags=re.M)


def stage(record, manifest, folder, name, **values):
    """Persist the current phase to task.json and the record's draft/checkpoint."""
    if values.get('status')=='running':
        manifest.pop('error',None)
        manifest.pop('error_kind',None)
    manifest.update(stage=name,updated_at=local_now(),**values)
    atomic_json(folder/'task.json',manifest)
    if record.meta_path.exists():record.metadata.update(json.loads(record.meta_path.read_text()))
    draft=record.metadata.setdefault('ai_note_summary_draft',{})
    draft.update(phase=name,total_parts=manifest.get('total_parts',0),review_task=manifest['id'])
    if name=='识别本节新内容':
        draft['parts']={p.stem.rsplit('-',1)[-1]:'已保存知识清单' for p in Path(folder).glob('coverage-part-*.json')}
    record.metadata.setdefault('summary_job', {})['checkpoint'] = {
        'review_task': manifest['id'], 'phase': name,
        'total_parts': draft.get('total_parts', 0),
        'completed_parts': len(draft.get('parts') or []),
        'updated_at': manifest['updated_at'],
    }
    record.save_metadata()
