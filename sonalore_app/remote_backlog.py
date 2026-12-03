"""Finish legacy pending clips using their saved audio and the local ASR model."""
import asyncio
import copy
import time
from pathlib import Path
from contextlib import nullcontext
from .background_wakeup import library_changes


class SilentSocket:
    async def send_json(self, value):pass


async def retry_once(store, manager, live_sessions, unavailable, claim=None, on_completed=None):
    identities=store.remote_backlog_ids() if hasattr(store,'remote_backlog_ids') else [row.id for row in store.list_records()]
    for recording_id in identities:
        if unavailable(recording_id):continue
        live=live_sessions.get(recording_id)
        record=live.recording if live else store.find(recording_id)
        if not record or (record.metadata.get('remote_backlog') or {}).get('status') in {'paused','cancelled'}:continue
        for ident, pending in list(record.metadata.get('pending_segments',{}).items()):
            if pending.get('state')=='processing' and live:continue
            if pending.get('retry_after',0)>time.time():continue
            config=copy.deepcopy(pending.get('config_snapshot') or {})
            if config.get('inference_settings',{}).get('asr_provider') not in {'remote_only','remote_preferred'}:continue
            folder=config.get('_remote_operation_dir')
            source = Path(folder) / 'audio.wav' if folder else None
            from .live_session import TranscriptionSession
            import soundfile as sf
            session=live or TranscriptionSession(SilentSocket(),manager,store)
            session.recording=record
            from .settings import SAMPLE_RATE
            from .audio import decode_audio_file
            if source is not None and source.is_file():
                audio = await asyncio.to_thread(lambda: sf.read(source, dtype='float32')[0])
            else:
                fallback = next((p for p in (getattr(record, 'working_audio_path', None),
                                            getattr(record, 'audio_path', None)) if p and p.is_file()), None)
                if fallback is None:
                    continue
                pcm = await asyncio.to_thread(decode_audio_file, fallback)
                audio = pcm[round(float(pending['start']) * SAMPLE_RATE):round(float(pending['end']) * SAMPLE_RATE)]
            if not len(audio):
                continue
            config['inference_settings'] = {'asr_provider': 'local'}
            config.pop('_remote_operation_dir', None)
            # The owner claim prevents another API writer from editing a
            # detached recording while this durable retry is transcribing.
            with claim(record.id) if claim else nullcontext():
                record.metadata['remote_backlog']={'status':'running','count':len(record.metadata['pending_segments']),
                    'message':f'本机补转片段 {ident}，录音已保留'}
                record.save_metadata()
                task=asyncio.create_task(session.run_final(audio,int(ident),config,'network_recovery',record,float(pending['start']),float(pending['end'])))
                if live:session.tasks.add(task)
                try:await task
                finally:
                    if live:session.tasks.discard(task)
                if not live:
                    await session.drain()
                remaining=len(record.metadata.get('pending_segments',{}))
                record.metadata['remote_backlog']={'status':'pending' if remaining else 'completed','count':remaining,
                    'message':'本机暂未完成补转，已保存片段将在稍后重试' if remaining else '已在本机补齐旧转写片段'}
                record.save_all()
            if not remaining and on_completed:on_completed(record.id)
            # One clip per sweep keeps other course/UI work responsive.
            return True
    return False


async def recovery_loop(store, manager, live_sessions, unavailable, claim=None, on_completed=None, on_idle=None):
    had_work=False
    while True:
        version=library_changes.version
        try:
            worked=await retry_once(store,manager,live_sessions,unavailable,claim,on_completed)
            if not worked and had_work and on_idle:
                on_idle()
            had_work=worked
            pending=bool(store.remote_backlog_ids()) if hasattr(store,'remote_backlog_ids') else worked
            await library_changes.wait(version,5 if pending else 300)
        except asyncio.CancelledError:raise
        except Exception:await library_changes.wait(version,30)
