"""Real-time transcription WebSocket route (/ws/transcribe)."""
from __future__ import annotations

import json
import os

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from sonalore_app.live_session import TranscriptionSession
from sonalore_app.request_security import websocket_origin_allowed


def register_live_ws_routes(host) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/transcribe")
    async def transcribe_socket(websocket: WebSocket) -> None:
        if not websocket_origin_allowed(
            websocket.headers.get("origin"),
            str(websocket.url),
            os.getenv("SONALORE_ALLOWED_ORIGINS", ""),
        ):
            await websocket.close(code=1008)
            return
        if host.service_draining or host.backup_manager.busy:
            await websocket.close(code=1013)
            return
        await websocket.accept()
        host.model_manager.client_connected()
        from sonalore_app.live_ownership import control_lock

        session = TranscriptionSession(websocket, host.model_manager, host.recording_store)
        await websocket.send_json({"type": "ready", "model_status": host.model_manager.status})
        try:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    if getattr(session, 'writer', None) is websocket:
                        await session.ingest(message["bytes"])
                    continue
                text = message.get("text")
                if not text:
                    continue
                payload = json.loads(text)
                kind = payload.get("type")
                if kind == "ping":
                    await websocket.send_json({"type": "pong"})
                    continue
                async with control_lock():
                    if getattr(session, 'discarding', False):
                        if kind not in {'config', 'start'}:
                            await websocket.send_json({'type': 'control_error', 'message': '这条录音已经停止并进入丢弃流程'})
                            continue
                        session = TranscriptionSession(websocket, host.model_manager, host.recording_store)
                    active = host.recording_store.active
                    canonical = host.live_sessions.get(active.id) if active else None
                    if kind == "config":
                        if getattr(session, 'writer', None) not in (None, websocket):
                            session = TranscriptionSession(websocket, host.model_manager, host.recording_store)
                        try:
                            values = host.ai_preferences.task_config(payload, operation='live')
                            pending = session.update_config({**payload, **values})
                        except (OSError, ValueError) as exc:
                            await websocket.send_json({"type": "config_error", "message": str(exc)})
                            continue
                        await websocket.send_json(
                            {
                                "type": "configured",
                                "pending": pending,
                                "warning": values.get('_ai_config_warning', ''),
                            }
                        )
                    elif kind in {"start", "end", "pause", "stop"}:
                        if active and host.recording_discard.busy(active.id):
                            await websocket.send_json(
                                {
                                    'type': 'start_error' if kind == 'start' else 'control_error',
                                    'message': '上一条录音正在安全丢弃，请完成后再开始',
                                }
                            )
                            continue
                        writer = getattr(canonical, 'writer', None) if canonical else None
                        takeover = kind == 'start' and payload.get('takeover') is True
                        if writer is not None and writer is not websocket and not takeover:
                            await websocket.send_json(
                                {
                                    "type": "start_error" if kind == 'start' else "end_error" if kind == 'end' else "control_error",
                                    "code": "writer_conflict",
                                    "message": "另一页面正在控制录音；如需接管，请明确选择接管录音",
                                }
                            )
                            continue
                        if canonical and writer is not websocket:
                            if (active.metadata.get('finalization') or {}).get('status') == 'running':
                                await websocket.send_json({"type": "end_error", "message": "录音正在结束保存"})
                                continue
                            if writer is not None:
                                canonical.writer = None
                                await canonical.pause(send_status=False)
                                try:
                                    await writer.send_json({"type": "ownership_lost", "message": "录音已由另一页面接管"})
                                except (RuntimeError, OSError, WebSocketDisconnect):
                                    pass
                            canonical.update_config(session.config)
                            session = canonical
                        try:
                            session.ws = websocket
                            session.writer = websocket
                            session.recording = active
                            if kind == 'start':
                                session.update_config(host.ai_preferences.task_config(session.config, operation='live'))
                                try:
                                    await session.start_or_resume()
                                finally:
                                    if session.recording is not None:
                                        host.live_sessions[session.recording.id] = session
                            elif kind in {'pause', 'stop'}:
                                await session.pause()
                            else:
                                summary_payload = payload.get('summary_payload')
                                if not isinstance(summary_payload, dict):
                                    summary_payload = {'config': session.config}
                                await host.begin_recording_end(session, summary_payload)
                        except (ValueError, OSError) as exc:
                            session.accepting_audio = False
                            if kind == 'start':
                                session.writer = None
                            await websocket.send_json(
                                {
                                    "type": "start_error" if kind == 'start' else "end_error",
                                    "message": str(exc),
                                }
                            )
        except WebSocketDisconnect:
            pass
        finally:
            async with control_lock():
                if getattr(session, 'writer', None) is websocket:
                    session.writer = None
                    if session.recording is not None and session.recording.id not in host.finalization_tasks:
                        await session.pause(send_status=False)
            host.model_manager.client_disconnected()

    host.transcribe_socket = transcribe_socket
    return router
