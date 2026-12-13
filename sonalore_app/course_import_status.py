"""Match lesson import states by stable replay IDs, never by editable titles."""
import hashlib


LABELS = {
    'completed': '已入库', 'slides_ready': '仅课件已归档', 'partial': '部分入库', 'running': '入库中',
    'queued': '已排队', 'paused': '已暂停', 'interrupted': '待继续',
    'removed': '已移除', 'slides_only': '课件已归档', 'new': '',
}


def video_ids(group):
    return [str(video['NewID']) for video in group.get('videos', []) if video.get('NewID')]


def slides_archived(entry):
    vga = entry.get('vga') or {}
    return (not entry.get('record_id') and entry.get('import_mode', 'slides_only') == 'slides_only'
            and vga.get('status') == 'completed' and bool(vga.get('asset_id')))


def recording_inventory(records):
    from .course_identity import record_sources
    return [{'id': record.id, 'status': record.metadata.get('status'),
             'source_filename': record.metadata.get('source_filename'),
             'sources': record_sources(record),
             'course_stream': {'keys': record.metadata.get('course_stream', {}).get('keys', []),
                               'paused': record.metadata.get('course_stream', {}).get('paused', False)}}
            for record in records]


VGA_FALLBACK_WARNING = 'VGA 提取不可用，已回退到本地资料库课件'


def lesson_import_statuses(groups, records, imports, queue_items):
    """Use live archives for completion and the durable queue/history for attempts."""
    records_by_id = {record['id']: record for record in records}
    queued_groups = {item['group']['id']: item['group'] for item in queue_items}
    history = [{**entry, 'id': ident,
                'video_ids': entry.get('video_ids') or video_ids(queued_groups.get(ident, {}))}
               for ident, entry in imports.items()]
    tasks = {entry['id']: entry for entry in history}
    # The queue is authoritative for a pending retry or an explicitly paused job.
    for item in queue_items:
        ident = item['group']['id']
        if item['state'] != 'completed':
            tasks[ident] = {**tasks.get(ident, {}), 'id': ident, 'state': item['state'],
                            'video_ids': video_ids(item['group'])}

    def record_keys(record):
        keys = set(record.get('course_stream', {}).get('keys', []))
        filename = record.get('source_filename') or ''
        if filename.endswith('.flac'):
            for prefix in ('smartclass_', 'njupt_smartclass_', 'bilibili_'):
                if filename.startswith(prefix):
                    keys.add(filename[len(prefix):-len('.flac')])
        return keys

    indexed_records = []
    for record in records:
        sources = (record.get('sources') or record.get('course_stream', {}).get('sources')
                   or record.get('course_replay_sources') or [])
        indexed_records.append((record, {str(s['video_id']) for s in sources if s.get('video_id')},
                                record_keys(record)))

    def pending_state(states):
        return next((state for state in ('running', 'queued', 'paused', 'interrupted', 'slides_only', 'removed')
                     if state in states), 'new')

    result = {}
    for group in groups:
        task = tasks.get(group['id'], {})
        # A recording can finish before OCR, material binding or note submission.
        vga = task.get('vga') or {}
        pending_binding = vga.get('status') == 'error'
        queue_state = task.get('state') if pending_binding or task.get('import_mode') == 'video_direct_no_asr' else None
        if queue_state == 'error':
            queue_state = 'interrupted'
        periods = []
        for video in group.get('videos') or [{'NewID': group['id']}]:
            ident = str(video['NewID'])
            single_key = hashlib.sha256(ident.encode()).hexdigest()[:20]
            keys = {group['id'], single_key}

            def matches(entry):
                ids = entry.get('video_ids') or []
                return ident in ids if ids else entry['id'] in keys

            matching_history = [entry for entry in history if matches(entry)]
            linked_ids = {entry.get('record_id') for entry in matching_history}
            matching_records = [record for record, ids, aliases in indexed_records
                                if (ident in ids if ids else bool(keys & aliases) or record['id'] in linked_ids)]
            archived = any(record.get('status') == 'completed' for record in matching_records)
            # A completed single period stays archived while its recording is
            # being supplemented with a newly available adjacent period.
            archived |= any(entry.get('state') == 'completed' and entry.get('record_id') in records_by_id
                            for entry in matching_history)
            states = []
            if not archived:
                for entry in tasks.values():
                    if matches(entry):
                        state = entry.get('state')
                        if state == 'completed':
                            state = 'slides_only' if slides_archived(entry) else 'removed'
                        states.append('interrupted' if state == 'error' else state)
                for record in matching_records:
                    states.append('paused' if record.get('course_stream', {}).get('paused') else
                                  'running' if record.get('status') in {'processing', 'active'} else 'interrupted')
            state = 'completed' if archived else pending_state(states)
            if queue_state in {'queued', 'running', 'paused', 'interrupted'}:
                state = queue_state
            periods.append({'video_id': ident, 'period': str(video.get('NodeName') or ''),
                            'state': state, 'label': LABELS[state]})
        completed = sum(period['state'] == 'completed' for period in periods)
        if periods and completed == len(periods):
            state = 'completed'
        else:
            state = pending_state({period['state'] for period in periods})
            if completed and state in {'new', 'removed', 'slides_only'}:
                state = 'partial'
        detail = '；'.join(f"第 {period['period']} 节：{period['label'] or '未入库'}" for period in periods)
        result[group['id']] = {'state': state, 'label': LABELS[state], 'detail': detail,
                               'completed': completed, 'total': len(periods), 'periods': periods}
        if archived_entry := imports.get(group['id']):
            if state == 'completed' and archived_entry.get('summary_generated'):
                result[group['id']]['detail'] += '；课堂笔记已完成'
        if pending_binding and state == 'interrupted':
            result[group['id']]['detail'] += '；' + (vga.get('error') or '课件绑定失败')
        elif state == 'interrupted' and task.get('message'):
            result[group['id']]['detail'] += '；' + task['message']
        if vga.get('status') == 'completed':
            result[group['id']]['vga_ready'] = True
            result[group['id']]['detail'] += '；VGA 课件 PDF 已归档'
        ids = set(video_ids(group))
        warnings = list(dict.fromkeys(warning for entry in history
            if entry['id'] == group['id'] or ids.intersection(entry.get('video_ids') or [])
            for warning in entry.get('warnings', [])
            if warning != VGA_FALLBACK_WARNING or (entry.get('vga') or {}).get('status') != 'completed'))
        if warnings:
            result[group['id']]['warnings'] = warnings
            result[group['id']]['detail'] += '；' + '；'.join(warnings)
    return result
