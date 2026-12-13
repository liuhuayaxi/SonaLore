"""Independent local course sync service, so a live recording need not restart."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.middleware.cors import CORSMiddleware

from .request_security import service_header
from .smartclass import (STATE_DIR, SavedAccounts, SmartClassClient, SmartClassError, private_json,
                        LoginRequired, course_key, current_term, lesson_groups, extract_audio, connection_error)
from .course_download import stream_audio
from .replay_bridge import replay_bridge_router
from .course_import_status import VGA_FALLBACK_WARNING, lesson_import_statuses, recording_inventory, video_ids
from .ai_preferences import ai_preferences, PROVIDER_FIELDS
from .api_protocol import api_mode, saved_provider
from .smartclass_vga import extract_courseware
from . import smartclass_pending as pending_rules
from .providers import IMPORT_MODES, ProviderError, get_provider, list_providers, provider_registry

ROOT = Path(__file__).resolve().parent.parent
status = {"state": "idle", "message": "请配置统一身份认证账号", "identity": None, "authenticated": False}
client = SmartClassClient()
job = None
catalog_job = None
last_session_check = 0.0
platform_lock = asyncio.Lock()
download_slots = asyncio.Semaphore(2)
queue_wakeup = asyncio.Event()
PIPELINE_CONCURRENCY = 3
course_rows = {}
provider_course_rows: dict[str, dict[str, dict]] = {}
group_rows = {}
stop_event = threading.Event()
WORKBENCH = "http://127.0.0.1:" + os.getenv("SONALORE_PORT", "8765")
service_draining = False
PLATFORM_TIMEOUT = 30
platform_workers = set()


async def platform_call(function, *args, accept=None):
    """Cancel the caller promptly while the worker retains exclusive client access."""
    cancelled = threading.Event()
    deadline = time.monotonic() + PLATFORM_TIMEOUT
    current_client = client
    def call():
        with current_client.operation(cancelled, deadline):
            current_client.check_operation()
            return function(*args)
    async def work():
        async with platform_lock:
            if not cancelled.is_set():
                result = await asyncio.to_thread(call)
                if not cancelled.is_set():
                    return accept(result) if accept else result
    worker = asyncio.create_task(work())
    platform_workers.add(worker)
    def finished(task):
        platform_workers.discard(task)
        if not task.cancelled():
            task.exception()
    worker.add_done_callback(finished)
    try:
        return await asyncio.wait_for(asyncio.shield(worker), PLATFORM_TIMEOUT)
    except asyncio.TimeoutError:
        cancelled.set()
        raise SmartClassError('学校响应超时，已结束本次检查，可以重试；已有课程列表已保留') from None
    except asyncio.CancelledError:
        cancelled.set()
        raise


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


imports = read_json(STATE_DIR / "imports.json", {})
options = read_json(STATE_DIR / "options.json", {})
options.setdefault('vga_extract', True)
queue_state = read_json(STATE_DIR / "queue.json", {"items": [], "paused": False})
for item in queue_state["items"]:
    if item.get("state") == "running":
        item["state"] = "paused" if queue_state.get("paused") else "interrupted"


def settle_queue_pause():
    """Drop a stale pause when nothing is left to run; paused_reason is 'user' or 'service'."""
    if queue_state.get("paused") and all(i.get("state") == "completed" for i in queue_state["items"]):
        queue_state["paused"] = False
    if not queue_state.get("paused"):
        queue_state.pop("paused_reason", None)


def auto_resume_service_pause():
    """A pause written by a service stop (not by the user) is lifted on startup."""
    if queue_state.get("paused") and queue_state.get("paused_reason") == "service":
        queue_state["paused"] = False
        queue_state.pop("paused_reason", None)
        for item in queue_state["items"]:
            if item.get("state") == "paused":
                item["state"] = "queued"
        save_queue()


settle_queue_pause()


def save_queue():
    private_json(STATE_DIR / "queue.json", queue_state)


def select_account_queue(username, legacy_owner):
    """Keep the active journal compatible with the launcher and park other accounts' queues."""
    global queue_state
    previous = queue_state.get("owner") or legacy_owner
    if previous == username and queue_state.get("owner"):
        return
    parked = dict(queue_state.get("other_accounts", {}))
    current = {key: value for key, value in queue_state.items() if key not in {"owner", "other_accounts"}}
    if previous and previous != username:
        parked[previous] = current
        current = parked.pop(username, {"items": [], "paused": False})
    selected = {**current, "owner": username, "other_accounts": parked}
    private_json(STATE_DIR / "queue.json", selected)
    queue_state = selected


def queue_view():
    return {"paused": queue_state.get("paused", False),
            "remaining": sum(i.get("state") != "completed" for i in queue_state["items"]),
            "items": [{
                "id": i["group"]["id"],
                "title": i["group"]["title"],
                "state": i["state"],
                "message": (imports.get(i["group"]["id"]) or {}).get("message", ""),
            } for i in queue_state["items"]]}

for item in imports.values():
    # The note PDF page-review phase was removed; older receipts may list it.
    if isinstance(item.get("phases"), dict):
        item["phases"].pop("review", None)
    if item.get("state") not in {"completed", "error", "interrupted"}:
        item.update(state="interrupted", message="服务已重启，可勾选原课次继续")
        for phase in item.get("phases", {}).values():
            if phase.get("state") == "running":
                phase.update(state="paused", detail="服务已重启，可继续已保存进度")


_last_import_save = 0.0


def save_imports(*, force=True):
    global _last_import_save
    now = time.monotonic()
    if not force and now - _last_import_save < 2:
        return
    private_json(STATE_DIR / "imports.json", imports)
    _last_import_save = now


PHASE_WEIGHTS = {"download": 25, "asr": 45, "correction": 10, "verification": 5, "vga": 5, "summary": 10}
VGA_MIN_LOCAL_COVERAGE = 0.60


def begin_import_progress(entry, run_options):
    mode = (run_options or {}).get("import_mode") or "audio_asr_plus_vga"
    if mode in ("video_direct_no_asr", "slides_only"):
        phases = {
            "download": {"label": "获取视频与字幕", "percent": 0, "detail": "等待开始", "state": "pending"},
            "vga": {"label": "提取视频课件与 OCR", "percent": 0, "detail": "等待视频流", "state": "pending"},
        }
        if mode == "video_direct_no_asr" and run_options.get("generate_summary", True):
            phases["summary"] = {"label": "直接生成图文笔记", "percent": 0, "detail": "等待课件提取", "state": "pending"}
    else:
        phases = {
            "download": {"label": "获取回放音频", "percent": 0, "detail": "等待开始", "state": "pending"},
            "asr": {"label": "转写设备待确认", "percent": 0, "detail": "等待音频", "state": "pending"},
        }
        if run_options.get("ai_correction", True):
            phases["correction"] = {"label": "首轮文字修正", "percent": 0, "detail": "等待转写", "state": "pending"}
            phases["verification"] = {"label": "独立文字复核", "percent": 0, "detail": "等待首轮修正", "state": "pending"}
        if run_options.get("vga_extract", True):
            phases["vga"] = {"label": "课件覆盖与 VGA 补充", "percent": 0, "detail": "等待转写归档", "state": "pending"}
        if run_options.get("generate_summary", True):
            phases["summary"] = {"label": "课堂笔记", "percent": 0, "detail": "等待转写完成", "state": "pending"}
    for key,old in entry.get('phases',{}).items():
        if key in phases and old.get('state')=='completed':phases[key]={**old,'label':phases[key]['label']}
    entry["phases"] = phases
    entry["progress"] = 0


def update_import_phase(entry, key, percent, detail, phase_state="running"):
    phase = entry.setdefault("phases", {}).get(key)
    if phase is None:
        return
    phase.update(
        percent=round(max(0, min(100, float(percent))), 1),
        detail=str(detail or ""),
        state=phase_state,
    )
    active_weights = {name: PHASE_WEIGHTS.get(name, 0) for name in entry["phases"]}
    total_weight = sum(active_weights.values()) or 1
    entry["progress"] = round(
        sum(entry["phases"][name]["percent"] * weight for name, weight in active_weights.items()) / total_weight,
        1,
    )


def complete_import_phase(entry, key, detail="已完成"):
    update_import_phase(entry, key, 100, detail, "completed")


def complete_import_progress(entry):
    for key in tuple(entry.get("phases", {})):
        if key == "vga" and entry["phases"][key].get("state") == "completed":
            continue
        complete_import_phase(entry, key)
    entry["progress"] = 100


async def defaults():
    saved = ai_preferences.read()
    providers = saved.get('function_providers', {})
    if providers.get('summary'):
        options['summary_provider'] = providers['summary']
        options['correction_provider'] = providers.get('correction') or providers['summary']
        options.setdefault('summary_system_prompt', providers['summary'].get('system_prompt') or saved.get('detailed_summary_prompt', ''))
        options.setdefault('abstract_system_prompt', saved.get('abstract_prompt', ''))
        options.setdefault('generate_summary', True)
        options.setdefault('ai_correction', True)
        private_json(STATE_DIR / 'options.json', options)
        return
    store = getattr(app.state, 'recording_store', None)
    if store is not None:
        for record in store.iter_records():
            provider = record.metadata.get("batch_options", {}).get("ai", {}).get("summary_provider")
            if isinstance(provider, dict) and saved_provider(provider).get("model"):
                options["summary_provider"] = {k: v for k, v in saved_provider(provider).items() if k in PROVIDER_FIELDS}
                correction = record.metadata.get("batch_options", {}).get("ai", {}).get("correction_provider") or provider
                options["correction_provider"] = {k: v for k, v in saved_provider(correction).items() if k in PROVIDER_FIELDS}
                break
    else:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as local:
            response = await local.get(WORKBENCH + "/api/library")
            response.raise_for_status()
            records = response.json().get("records", [])
            for record in records:
                provider = record.get("batch_options", {}).get("ai", {}).get("summary_provider")
                if isinstance(provider, dict) and saved_provider(provider).get("model"):
                    options["summary_provider"] = {k: v for k, v in saved_provider(provider).items() if k in PROVIDER_FIELDS}
                    correction = record.get("batch_options", {}).get("ai", {}).get("correction_provider") or provider
                    options["correction_provider"] = {k: v for k, v in saved_provider(correction).items() if k in PROVIDER_FIELDS}
                    break
    options.setdefault("generate_summary", True)
    options.setdefault("ai_correction", True)
    private_json(STATE_DIR / 'options.json', options)


async def reconcile_imports():
    """Reflect notes completed later in the workbench, only for imported records."""
    if not imports:
        return
    pending_items = [
        item for item in imports.values()
        if item.get("record_id") and not (item.get("state") == "completed" and item.get("summary_generated"))
    ]
    if not pending_items:
        return
    store = getattr(app.state, 'recording_store', None)
    if store is not None:
        records = {}
        for item in pending_items:
            rid = item.get("record_id")
            if rid and rid not in records:
                rec = store.find(rid)
                if rec is not None:
                    meta = rec.metadata
                    summary_note = meta.get("ai_note_summary")
                    records[rid] = {
                        "id": rec.id,
                        "status": meta.get("status"),
                        "summary_job": meta.get("summary_job") or {},
                        "has_ai_summary": bool(isinstance(summary_note, dict) and summary_note.get("summary")),
                        "ai_note_summary": summary_note if isinstance(summary_note, dict) else {},
                    }
    else:
        async with httpx.AsyncClient(timeout=5, trust_env=False) as local:
            r = await local.get(WORKBENCH + "/api/library")
            r.raise_for_status()
            records = {item["id"]: item for item in r.json().get("records", [])}
    changed = False
    for item in pending_items:
        record = records.get(item.get("record_id"))
        # Older releases closed the queue after an unconfirmed note handoff.
        # Reopen only proven orphaned submissions; a live/saved note owns its own retries.
        summary = (item.get("phases") or {}).get("summary") or {}
        if (record and item.get("state") == "completed" and not item.get("summary_generated")
                and summary.get("state") in {"running", "error"}
                and not (record.get("summary_job") or {}).get("status")
                and not record.get("has_ai_summary") and not (record.get("ai_note_summary") or {}).get("summary")):
            item.update(state="error", message="笔记尚未提交成功，可重试此课次")
            update_import_phase(item, "summary", 0, item["message"], "error")
            changed = True
        if record and record.get("status") == "completed" and record.get("summary_job", {}).get("status") == "completed":
            ident = record["id"]
            complete_import_progress(item)
            item.update(state="completed", message="已归档为一份课堂笔记", progress=100, summary_generated=True,
                        bundle=WORKBENCH + f"/api/recordings/{ident}/download/bundle",
                        summary=WORKBENCH + f"/api/recordings/{ident}/download/ai-summary")
            changed = True
    if changed:
        save_imports()
        # A note may finish through the task center after the replay runner
        # disconnects. Reconcile the queue too, or resume generates it again.
        for queued in queue_state["items"]:
            state = imports.get(queued["group"]["id"], {}).get("state")
            if state == "completed" or (state == "error" and queued["state"] == "completed"):
                queued["state"] = state
        save_queue()


@asynccontextmanager
async def lifespan(app):
    global job
    saved = SavedAccounts(STATE_DIR).credentials()
    if saved:
        select_account_queue(saved[0], saved[0])
        job = asyncio.create_task(connect(*saved, False))
    yield
    stop_event.set()
    queue_wakeup.set()
    if job and not job.done():
        await job
    if catalog_job and not catalog_job.done():
        await catalog_job
    client.close()


from .platform_support import register_web_mime_types

register_web_mime_types()
app = FastAPI(title="课程回放自动转写", lifespan=lifespan)
app.include_router(replay_bridge_router(client, platform_lock))
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:8765", "http://localhost:8765"],
                   allow_methods=["POST", "PUT", "DELETE"], allow_headers=["Content-Type", "X-SonaLore-Client", "X-QwenASR-Client"])


@app.middleware("http")
async def local_requests(request: Request, call_next):
    path = request.url.path
    is_service_control = "/api/service/" in path
    if service_draining and request.method not in {"GET", "HEAD"} and not is_service_control:
        return JSONResponse({"detail": "服务正在安全退出，请重新启动后继续"}, status_code=503)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
        origin = request.headers.get("origin")
        bridge = path.endswith("/api/options") and origin in {"http://127.0.0.1:8765", "http://localhost:8765"}
        if (origin != expected and not bridge) or service_header(request.headers, 'client') != "smartclass":
            return JSONResponse({"detail": "请通过本机课程同步页面操作"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'"
    return response


class Credentials(BaseModel):
    username: str = Field(default="", max_length=200)
    password: SecretStr | None = None
    save: bool = False
    replay_only: bool = False
    provider_id: str = "njupt_smartclass"
    sessdata: str = ""


class ResolveUrlRequest(BaseModel):
    provider_id: str = "bilibili"
    query: str = Field(min_length=1, max_length=2000)
    category: str | None = ""


class SavedAccountSelection(BaseModel):
    username: str = Field(default="", max_length=200)
    provider_id: str = ""


class ReconnectOptions(BaseModel):
    username: str | None = Field(default=None, max_length=200)
    replay_only: bool = False


@app.get("/", response_class=HTMLResponse)
async def index():
    return (ROOT / "static" / "smartclass.html").read_text(encoding="utf-8")


@app.post("/api/service/{action}")
async def service_stop_guard(action: str, request: Request):
    global service_draining
    token = os.getenv("SONALORE_INSTANCE")
    if not token or service_header(request.headers, 'control') != token:
        raise HTTPException(403, "请使用本机停止服务启动器")
    if action == "cancel-stop":
        service_draining = False
        return {"ready": False}
    if action == "request-stop":
        service_draining = True
        await stop("service")
        return {"ready": True}
    if action != "prepare-stop":
        raise HTTPException(404, "操作不存在")
    if (job and not job.done()) or (catalog_job and not catalog_job.done()):
        raise HTTPException(409, "课程任务仍在进行，请先暂停队列")
    service_draining = True
    return {"ready": True}


@app.get("/api/providers")
async def get_providers():
    active = options.get("provider_id", "njupt_smartclass")
    return {
        "providers": provider_registry.list_public_info(),
        "active_provider": active,
        "default_provider": active,
        "import_modes": list(IMPORT_MODES),
        "admin_providers": provider_registry.list_all_providers_admin(),
    }


@app.get("/api/providers/settings")
async def get_provider_settings():
    return {
        "providers": provider_registry.list_all_providers_admin(),
        "settings": provider_registry.get_settings(),
        "plugins_dir": str(provider_registry.plugins_dir),
        "import_modes": list(IMPORT_MODES),
    }


@app.put("/api/providers/settings")
async def put_provider_settings(request: Request):
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, "无效的 JSON 请求体") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "设置内容必须为 JSON 对象")
    try:
        saved = provider_registry.save_settings(payload)
    except (ValueError, ProviderError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "saved": True,
        "settings": saved,
        "providers": provider_registry.list_all_providers_admin(),
    }


@app.post("/api/providers/custom")
async def upsert_custom_provider(request: Request):
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, "无效的 JSON 请求体") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "自定义来源配置必须为 JSON 对象")
    try:
        provider_info = provider_registry.upsert_custom_provider(payload)
    except (ValueError, ProviderError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "saved": True,
        "provider": provider_info,
        "providers": provider_registry.list_all_providers_admin(),
    }


@app.delete("/api/providers/custom/{provider_id}")
async def delete_custom_provider(provider_id: str):
    try:
        deleted = provider_registry.delete_custom_provider(provider_id)
    except (ValueError, ProviderError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, f"未找到自定义课程来源：{provider_id}")
    if options.get("provider_id") == provider_id:
        options["provider_id"] = "njupt_smartclass"
        private_json(STATE_DIR / "options.json", options)
    return {
        "deleted": True,
        "provider_id": provider_id,
        "providers": provider_registry.list_all_providers_admin(),
    }


@app.post("/api/providers/reload")
async def reload_providers():
    provider_registry.discover(force=True)
    return {
        "reloaded": True,
        "providers": provider_registry.list_all_providers_admin(),
        "settings": provider_registry.get_settings(),
        "plugins_dir": str(provider_registry.plugins_dir),
    }


@app.post("/api/resolve-url")
async def resolve_provider_url(data: ResolveUrlRequest):
    provider = get_provider(data.provider_id)
    if provider is None:
        raise HTTPException(404, f"未找到课程来源插件：{data.provider_id}")
    category = str(data.category or "")
    try:
        resolved = await asyncio.to_thread(provider.resolve_query, data.query, category=category)
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"连接 {provider.short_label} 失败，请检查网络后重试") from exc
    groups = [g.to_dict() if hasattr(g, "to_dict") else dict(g) for g in resolved]
    if groups:
        ckey = str(groups[0].get("course_key") or f"{data.provider_id}:resolved")
        cname = str(category or groups[0].get("course_name") or provider.short_label)
        provider_course_rows.setdefault(data.provider_id, {})[ckey] = {
            "key": ckey,
            "CourseName": cname,
            "TeacherName": groups[0].get("teacher", ""),
            "VideoTotal": len(groups),
            "provider_id": data.provider_id,
        }
        for g in groups:
            if category:
                g["course_name"] = category
            g.setdefault("provider_id", data.provider_id)
            group_rows[g["id"]] = g
    states = await import_statuses(groups)
    return {
        "provider_id": data.provider_id,
        "course_key": groups[0].get("course_key") if groups else "",
        "groups": [{**g, "import_status": states.get(g["id"], {"state": "new", "label": ""})} for g in groups],
    }


@app.get("/api/status")
async def get_status(course: str = '', provider_id: str = ''):
    groups = [group for group in group_rows.values() if group.get('course_key') == course] if course else []
    from .course_phase_status import lesson_phases
    store=getattr(app.state,'recording_store',None)
    shown=[{**entry,'phases':lesson_phases(entry,store.find(entry.get('record_id','')) if store else None)}
           for entry in imports.values() if entry.get('state') in {'running','queued'}]
    accounts = SavedAccounts(STATE_DIR)
    active_pid = provider_id or options.get("provider_id", "njupt_smartclass")
    if provider_id and provider_id != "njupt_smartclass":
        visible_courses = list(provider_course_rows.get(provider_id, {}).values())
    else:
        visible_courses = [
            row for row in course_rows.values()
            if (row.get("provider_id") or "njupt_smartclass") == "njupt_smartclass"
        ]
    return {**status, "service": "courses", "pid": os.getpid(), "instance": os.getenv("SONALORE_INSTANCE", ""),
            "credentials_saved": bool(accounts.accounts), "saved_accounts": accounts.public(),
            "preferred_account": accounts.preferred, "active_account": client.username,
            "term": current_term(), "courses": visible_courses,
            "imports": shown,
            "options": options, "queue": queue_view(),
            "providers": provider_registry.list_public_info(),
            "active_provider": active_pid,
            "lesson_course": course, "lesson_statuses": await import_statuses(groups)}


@app.get('/api/resources')
async def get_resources():
    from .asr_resources import course_resources
    entries = [dict(entry, id=ident) for ident, entry in list(imports.items())
               if entry.get('state') in {'running', 'queued'}]
    return {'lessons': await course_resources(entries, getattr(app.state, 'recording_store', None))}


async def import_statuses(groups):
    if not groups:
        return {}
    store = getattr(app.state, 'recording_store', None)
    if store is not None:
        records = recording_inventory(store.list_records())
    else:
        # Compatibility with the standalone course service.
        async with httpx.AsyncClient(timeout=5, trust_env=False) as local:
            response = await local.get(WORKBENCH + '/api/library')
            response.raise_for_status()
            records = response.json().get('records', [])
    return lesson_import_statuses(groups, records, imports, queue_state['items'])


async def connect(username, password, save, replay_only=False):
    if replay_only:
        status.update(identity=None, authenticated=False)
    status.update(state="connecting", message="正在通过南邮统一身份认证登录…", session_check="checking")

    def activate(result):
        global queue_state
        identity, user, cookies = result
        accounts = SavedAccounts(STATE_DIR)
        previous_queue = queue_state
        private_json(STATE_DIR / "identity.json", user)
        select_account_queue(username, client.username or accounts.preferred)
        if save:
            try:
                accounts.remember(username, password, identity.get("name", ""))
            except OSError:
                if queue_state is not previous_queue:
                    private_json(STATE_DIR / "queue.json", previous_queue)
                    queue_state = previous_queue
                raise
        if client.username != username:
            course_rows.clear()
            group_rows.clear()
            pending_cache.clear()
            status["account_revision"] = time.time_ns()
        client.use_account(username, user, cookies)
        return identity

    try:
        identity = await platform_call(client.verify_account, username, password, accept=activate)
        status.update(state="connected" if replay_only else "syncing", identity=identity, authenticated=True, session_check="ready",
                      message="登录成功，可以返回回放" if replay_only else "登录成功，正在获取本学期课程…")
        if replay_only:
            return
        await load_courses()
        try:
            await defaults()
            await reconcile_imports()
        except (httpx.HTTPError, ValueError):
            pass
        auto_resume_service_pause()
        if not queue_state.get("paused") and any(i["state"] in {"queued", "interrupted"} for i in queue_state["items"]):
            stop_event.clear()
            await run_queue()
    except SmartClassError as exc:
        status.update(state="error", message=str(exc), session_check="error")
    except httpx.HTTPError as exc:
        status.update(state="error", message=connection_error(exc, client.last_stage), session_check="error")
    except OSError:
        status.update(state="error", message="本机账号资料写入失败，请检查磁盘空间和文件权限后重试", session_check="error")
    except Exception:
        status.update(state="error", message="学校响应格式发生变化，需要检查适配")


@app.post("/api/connect")
async def connect_account(data: Credentials):
    global job
    if data.provider_id and data.provider_id != "njupt_smartclass":
        provider = get_provider(data.provider_id)
        if provider is None:
            raise HTTPException(404, f"未找到课程来源插件：{data.provider_id}")
        raw_pw = data.password.get_secret_value() if data.password is not None else ""
        creds = {"username": data.username.strip(), "password": raw_pw, "sessdata": data.sessdata or raw_pw}
        try:
            ident = await asyncio.to_thread(provider.authenticate, creds, save=data.save)
        except ProviderError as exc:
            raise HTTPException(400, str(exc)) from exc
        loaded_courses = []
        if getattr(provider, "kind", "") == "catalog":
            try:
                loaded_courses = await _load_provider_courses(data.provider_id)
            except Exception:
                loaded_courses = []
        return {
            "started": True,
            "provider_id": data.provider_id,
            "identity": ident.to_dict() if hasattr(ident, "to_dict") else dict(ident),
            "courses": loaded_courses,
        }
    if (job and not job.done()) or (catalog_job and not catalog_job.done()):
        raise HTTPException(409, "已有任务正在进行")
    password = data.password.get_secret_value() if data.password is not None else ""
    if not data.username.strip():
        raise HTTPException(400, "请输入学号或工号")
    if not password or len(password) > 2000:
        raise HTTPException(400, "请输入有效密码")
    status.update(state="connecting", session_check="checking")
    job = asyncio.create_task(connect(data.username.strip(), password, data.save, data.replay_only))
    return {"started": True}


@app.post("/api/reconnect")
async def reconnect(data: ReconnectOptions = ReconnectOptions()):
    global job
    if (job and not job.done()) or (catalog_job and not catalog_job.done()):
        raise HTTPException(409, "已有任务正在进行")
    saved = SavedAccounts(STATE_DIR).credentials(data.username)
    if not saved:
        raise HTTPException(400, "该账号尚未保存密码，请输入账号和密码登录")
    status.update(state="connecting", session_check="checking")
    job = asyncio.create_task(connect(*saved, True, data.replay_only))
    return {"started": True}


@app.post("/api/accounts/forget")
async def forget_account(data: SavedAccountSelection):
    if data.provider_id and data.provider_id != "njupt_smartclass":
        provider = get_provider(data.provider_id)
        if provider is None:
            raise HTTPException(404, f"未找到课程来源插件：{data.provider_id}")
        forgotten = await asyncio.to_thread(provider.forget_account, data.username)
        return {"forgotten": bool(forgotten), "provider_id": data.provider_id}
    if (job and not job.done()) or (catalog_job and not catalog_job.done()):
        raise HTTPException(409, "请等待当前任务结束")
    accounts = SavedAccounts(STATE_DIR)
    if data.username in accounts.accounts:
        accounts.forget(data.username)
    return {"forgotten": True}


def check_idle():
    if job and not job.done():
        raise HTTPException(409, "已有任务正在进行，请等待或停止当前任务")


async def load_courses(*, verify_session=False):
    def load():
        identity = client.ensure_login() if verify_session else None
        return identity, client.courses()
    identity, rows = await platform_call(load)
    if verify_session:
        status.update(identity=identity, authenticated=True)
    course_rows.clear()
    group_rows.clear()
    for row in rows:
        course_rows[course_key(row)] = {**row, "key": course_key(row), "provider_id": "njupt_smartclass"}
    status["course_revision"] = time.time_ns()
    if status.get("state") != "running":
        status.update(state="connected", message=f"本学期 {len(rows)} 条课程记录，选择课程查看回放")


@app.post("/api/ensure-session")
async def ensure_session(data: ReconnectOptions = ReconnectOptions()):
    """Page entry checks authentication and refreshes discovery without resuming imports."""
    global catalog_job, last_session_check
    if ((catalog_job and not catalog_job.done()) or status.get("state") in {"connecting", "syncing"}
            or (status.get("authenticated") and time.monotonic() - last_session_check < 10)):
        return {"started": False}
    last_session_check = time.monotonic()
    async def check():
        running = status.get("state") == "running"
        status["session_check"] = "checking"
        status["authenticated"] = False
        if not running:
            status.update(state="syncing", message="正在检查登录并更新课程…")
        try:
            if data.replay_only:
                identity = await platform_call(client.ensure_login)
                status.update(identity=identity, authenticated=True)
                if not running:
                    status.update(state="connected", message="登录已确认，可以返回学校页面")
            else:
                await load_courses(verify_session=True)
            status["session_check"] = "ready"
        except (SmartClassError, httpx.HTTPError) as exc:
            status["session_check"] = "error"
            if isinstance(exc, LoginRequired):
                status.update(authenticated=False, identity=None)
            message = connection_error(exc, client.last_stage) if isinstance(exc, httpx.HTTPError) else str(exc)
            if not running:
                status.update(state="error", message=message)
        except Exception:
            status["session_check"] = "error"
            if not running:
                status.update(state="error", message="学校响应格式发生变化，需要检查适配")
    catalog_job = asyncio.create_task(check())
    return {"started": True}


@app.post("/api/cancel-connection")
async def cancel_connection():
    global last_session_check
    tasks = [catalog_job] if catalog_job and not catalog_job.done() else []
    if status.get('state') in {'connecting', 'syncing'} and job and not job.done():
        tasks.append(job)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    last_session_check = time.monotonic()
    status['session_check'] = 'cancelled'
    if status.get('state') != 'running':
        status.update(state='connected' if status.get('authenticated') else 'idle',
                      message='已取消登录或课程刷新，已有课程列表已保留')
    return {'cancelled': True}


@app.post("/api/refresh")
async def refresh_courses():
    global catalog_job
    if status.get("state") in {"connecting", "syncing"}:
        raise HTTPException(409, "正在连接或刷新课程，请稍后重试")
    if catalog_job and not catalog_job.done():
        return {"started": False}
    if not status.get("identity"):
        raise HTTPException(400, "请先登录")
    async def refresh():
        if status.get("state") != "running":
            status.update(state="syncing", message="正在刷新本学期课程…")
        try:
            await load_courses(verify_session=True)
        except SmartClassError as exc:
            if status.get("state") != "running":
                status.update(state="error", message=str(exc))
        except Exception:
            if status.get("state") != "running":
                status.update(state="error", message="刷新课程失败，请重新连接账号后重试")
    catalog_job = asyncio.create_task(refresh())
    return {"started": True}


def check_account_revision(revision):
    if revision != status.get("account_revision"):
        raise HTTPException(409, "登录账号已切换，请刷新课程列表")


def selection_index_path(owner, course):
    digest = hashlib.sha256(json.dumps([owner, course]).encode()).hexdigest()
    return STATE_DIR / "lesson-selections" / (digest + ".json")


def remember_selections(course, groups):
    # Only cache the identity needed to accept a displayed lesson after restart.
    # The worker resolves fresh playback information under the same account.
    owner = client.username
    if not owner or not groups:
        return
    path = selection_index_path(owner, course)
    entries = {g["id"]: {k: g[k] for k in ("id", "title", "course_name", "course_key", "start", "stop")}
               for g in groups}
    previous = read_json(path, {})
    if any(previous.get(key) != value for key, value in entries.items()):
        private_json(path, {**previous, **entries})


def _provider_supports_pending(provider_id: str) -> bool:
    if not provider_id or provider_id == "njupt_smartclass":
        return True
    provider = get_provider(provider_id)
    if provider is None:
        return False
    return bool(getattr(provider, "capabilities", {}).get("supports_pending", False))


def _normalize_provider_course(provider_id: str, item) -> dict:
    raw = item.to_dict() if hasattr(item, "to_dict") else dict(item)
    key = str(raw.get("key") or raw.get("course_key") or "")
    name = str(raw.get("CourseName") or raw.get("name") or key)
    teacher = str(raw.get("TeacherName") or raw.get("teacher") or "")
    total = int(raw.get("VideoTotal") or raw.get("lesson_count") or 0)
    return {
        **raw,
        "key": key,
        "CourseName": name,
        "TeacherName": teacher,
        "VideoTotal": total,
        "provider_id": provider_id,
    }


async def _load_provider_courses(provider_id: str, term: str | None = None) -> list[dict]:
    provider = get_provider(provider_id)
    if provider is None:
        raise HTTPException(404, f"未找到课程来源插件：{provider_id}")
    raw_courses = await asyncio.to_thread(provider.list_courses, term)
    bucket = {}
    for item in raw_courses or []:
        row = _normalize_provider_course(provider_id, item)
        if row["key"]:
            bucket[row["key"]] = row
    provider_course_rows[provider_id] = bucket
    return list(bucket.values())


async def _load_provider_lessons(provider_id: str, course: str) -> list[dict]:
    provider = get_provider(provider_id)
    if provider is None:
        raise HTTPException(404, f"未找到课程来源插件：{provider_id}")
    if getattr(provider, "kind", "") == "url_input":
        groups = [
            g for g in group_rows.values()
            if g.get("course_key") == course and (g.get("provider_id") or "") == provider_id
        ]
    else:
        raw_groups = await asyncio.to_thread(provider.list_lessons, course)
        groups = [g.to_dict() if hasattr(g, "to_dict") else dict(g) for g in (raw_groups or [])]
        for g in groups:
            g.setdefault("provider_id", provider_id)
            g.setdefault("course_key", course)
            group_rows[g["id"]] = g
        bucket = provider_course_rows.setdefault(provider_id, {})
        if course in bucket:
            bucket[course]["VideoTotal"] = len(groups)
    states = await import_statuses(groups)
    return [{**group, "import_status": states.get(group["id"], {"state": "new", "label": ""})} for group in groups]


@app.get("/api/courses")
async def list_provider_courses(provider_id: str = "njupt_smartclass", term: str | None = None):
    if not provider_id or provider_id == "njupt_smartclass":
        courses = [
            row for row in course_rows.values()
            if (row.get("provider_id") or "njupt_smartclass") == "njupt_smartclass"
        ]
        return {"provider_id": "njupt_smartclass", "courses": courses}
    try:
        courses = await _load_provider_courses(provider_id, term=term)
        return {"provider_id": provider_id, "courses": courses}
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "获取课程列表失败，请刷新登录状态后重试") from exc


async def load_course_groups(course, *, provider_id: str = ""):
    """Fetch one course's lessons (with import_status) and register them in group_rows."""
    if provider_id and provider_id != "njupt_smartclass":
        return await _load_provider_lessons(provider_id, course)
    row = course_rows.get(course)
    if row is None:
        for pid, bucket in provider_course_rows.items():
            if course in bucket:
                return await _load_provider_lessons(pid, course)
        raise HTTPException(409, "课程列表已更新，请重新选择")
    row_provider = str(row.get("provider_id") or "njupt_smartclass")
    if row_provider != "njupt_smartclass":
        return await _load_provider_lessons(row_provider, course)
    revision = status.get("account_revision")
    def load():
        check_account_revision(revision)
        return client.ensure_login(), client.videos(row)
    identity, videos = await platform_call(load)
    check_account_revision(revision)
    status.update(identity=identity, authenticated=True)
    groups = lesson_groups(videos, course_rows[course])
    course_rows[course]["VideoTotal"] = len(videos)
    remember_selections(course, groups)
    group_rows.update({g["id"]: g for g in groups})
    states = await import_statuses(groups)
    check_account_revision(revision)
    return [{**group, 'import_status': states[group['id']]} for group in groups]


@app.get("/api/lessons")
async def lessons(course: str, provider_id: str = ""):
    if provider_id and provider_id != "njupt_smartclass":
        try:
            return {"groups": await load_course_groups(course, provider_id=provider_id)}
        except ProviderError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (SmartClassError, httpx.HTTPError, ValueError):
            raise HTTPException(502, "获取回放失败，请刷新登录状态后重试")
    in_external = any(course in bucket for bucket in provider_course_rows.values())
    if course not in course_rows and not in_external:
        raise HTTPException(404, "请先选择本学期课程")
    try:
        return {"groups": await load_course_groups(course)}
    except (SmartClassError, httpx.HTTPError, ValueError):
        raise HTTPException(502, "获取回放失败，请刷新登录状态后重试")


pending_cache = {}
PENDING_TTL = 120
PENDING_DELAY = 0.2


@app.get("/api/pending")
async def pending(days: int = 3, refresh: bool = False):
    """Unimported recent lessons across all non-excluded courses (needs a logged-in session).

    GET /course/api/pending?days=3[&refresh=true] -> {"items": [...], "hidden": [...], "days": 3, "generated_at": ISO}
    Each entry: {group_id, course_key, course_name, teacher, date, start, stop, title, periods, duration};
    hidden entries add hidden_reason: user_lesson | user_course | rule | local_recording.
    Only lessons with import_status 'new', already ended, dated within the last `days` days
    (Asia/Shanghai, today inclusive). Results are cached for ~2 minutes. Import the items with
    POST /course/api/import {"ids": [group_id...], "course": course_key} (one course per request)."""
    days = min(max(days, 1), 31)
    if not status.get("identity") or not course_rows:
        raise HTTPException(400, "请先登录并加载本学期课程")
    cached = pending_cache.get(days)
    if cached and not refresh and time.monotonic() - cached[0] < PENDING_TTL:
        return cached[1]
    rules = pending_rules.load_rules()
    groups = []
    revision = status.get("account_revision")
    for key, course in list(course_rows.items()):
        check_account_revision(revision)
        course_pid = str(course.get("provider_id") or "njupt_smartclass")
        if not _provider_supports_pending(course_pid):
            continue
        if pending_rules.course_excluded(course, rules):
            continue
        try:
            groups += await load_course_groups(key)
        except (SmartClassError, httpx.HTTPError, ValueError):
            raise HTTPException(502, "获取回放失败，请刷新登录状态后重试")
        await asyncio.sleep(PENDING_DELAY)
    for provider in provider_registry.list_providers():
        pid = provider.provider_id
        if pid == "njupt_smartclass" or not _provider_supports_pending(pid):
            continue
        for key, course in list(provider_course_rows.get(pid, {}).items()):
            if pending_rules.course_excluded(course, rules):
                continue
            try:
                groups += await load_course_groups(key, provider_id=pid)
            except (ProviderError, SmartClassError, httpx.HTTPError, ValueError):
                continue
            await asyncio.sleep(PENDING_DELAY)
    store = getattr(app.state, 'recording_store', None)
    check_account_revision(revision)
    local = pending_rules.local_recording_keys(store.list_records()) if store is not None else set()
    items, hidden = pending_rules.split_pending(groups, days, rules, local)
    result = {"items": items, "hidden": hidden, "days": days, "generated_at": datetime.now(pending_rules.TZ).isoformat(timespec='seconds')}
    pending_cache[days] = (time.monotonic(), result)
    return result


@app.get("/api/import-rules")
async def get_import_rules():
    pending_rules.ensure_rules_file()
    return pending_rules.load_rules()


@app.put("/api/import-rules")
async def put_import_rules(request: Request):
    try:
        rules = pending_rules.save_rules(await request.json())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    pending_cache.clear()
    return rules


@app.post("/api/options")
async def set_options(request: Request):
    data = await request.json()
    updates = {}
    if 'vga_extract' in data and not isinstance(data['vga_extract'], bool):
        raise HTTPException(400, 'VGA 提取选项必须为布尔值')
    if 'import_mode' in data and data['import_mode'] not in IMPORT_MODES:
        raise HTTPException(400, f"无效的导入模式：{data['import_mode']}")
    for name in ("summary_provider", "correction_provider"):
        provider = data.get(name)
        if provider:
            if not isinstance(provider, dict):
                raise HTTPException(400, 'AI 功能配置无效')
            try:
                mode = api_mode(provider)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            updates[name] = {k: v for k, v in provider.items() if k in PROVIDER_FIELDS}
            updates[name].update(api_mode=mode, transport='api')
    options.update(updates)
    for key in ("summary_system_prompt", "abstract_system_prompt", "generate_summary", "ai_correction", "vga_extract", "import_mode", "provider_id"):
        if key in data:
            options[key] = data[key]
    private_json(STATE_DIR / "options.json", options)
    return {"saved": True}


import_completed_hooks = []  # callables(entry) run after a lesson import completes


def category_for(name, profiles):
    def norm(text):
        text = re.sub(r"[（(].*?[）)]", "", text)
        return re.sub(r"(?:双语|[ABC])$", "", text).replace(" ", "")
    return next((key for key in profiles if norm(key) == norm(name)), name)


async def consume_stream(local, path, entry, **kwargs):
    complete = None
    async with local.stream("POST", WORKBENCH + path, **kwargs) as response:
        if response.status_code != 200:
            raise SmartClassError(f"文件转写服务返回 HTTP {response.status_code}")
        async for line in response.aiter_lines():
            if stop_event.is_set():
                raise SmartClassError("已停止，重新选择此课次可从已保存位置继续")
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("session"):
                entry["record_id"] = event["session"]["id"]
                save_imports()
            if event.get("type") == "error":
                raise SmartClassError("文件转写中断，已完成段落保留；重新勾选课次可继续")
            if event.get("stage"):
                event_progress = float(event.get("progress", 0) or 0)
                entry["message"] = event["stage"]
                if event_progress <= 68:
                    asr_percent = max(1, min(100, (event_progress - 7) * 100 / 61))
                    update_import_phase(entry, "asr", asr_percent, event["stage"])
                else:
                    complete_import_phase(entry, "asr", "语音转写已完成")
                    correction_percent = min(99, (event_progress - 68) * 100 / 27)
                    update_import_phase(entry, "correction", correction_percent, event["stage"])
                status["message"] = f"{entry['title']}：{event['stage']}"
            if event.get("type") == "complete":
                complete = event["session"]
                complete_import_phase(entry, "asr", "语音转写已完成")
                complete_import_phase(entry, "correction", "AI 精修已完成")
    if not complete:
        raise SmartClassError("转写连接已中断，可重新勾选课次继续")
    return complete


async def import_stream(local, group, config, entry, run_options: dict | None = None):
    """The decoder blocks only on durable upload, while the main server runs ASR."""
    headers = {"X-SonaLore-Client": "smartclass"}
    active_options = run_options if run_options is not None else options
    provider_id = str(
        active_options.get("provider_id")
        or group.get("provider_id")
        or entry.get("provider_id")
        or "njupt_smartclass"
    )
    source_meta: dict = {}
    store=getattr(app.state,'recording_store',None)
    cached=store.find(entry.get('record_id','')) if store else None
    saved=cached.metadata.get('course_stream',{}) if cached else {}
    cached_sources=saved.get('sources') or []
    local_complete=bool(saved.get('input_complete') and cached_sources
        and (group['id'] in saved.get('keys',[]) or cached.metadata.get('source_filename')==f"smartclass_{group['id']}.flac")
        and {str(s['video_id']) for s in cached_sources}==set(video_ids(group)))
    if local_complete:
        # Creation verifies every retained chunk hash before starting the AI
        # pipeline. Completed input needs no fresh campus URL or download.
        sources=cached_sources
        complete_import_phase(entry,'download','完整音频已在本地，核对分片后继续')
    elif provider_id != "njupt_smartclass":
        update_import_phase(entry, "download", 1, "正在获取回放音轨地址")
        provider = get_provider(provider_id)
        if provider is None:
            raise SmartClassError(f"未找到课程来源插件：{provider_id}")
        try:
            media_manifest = await asyncio.to_thread(provider.resolve_media, group, mode="audio_asr_plus_vga")
        except ProviderError as exc:
            raise SmartClassError(str(exc)) from exc
        raw_tracks = media_manifest.audio_segments or media_manifest.video_segments
        sources = [
            seg.to_dict() if hasattr(seg, "to_dict") else dict(seg)
            for seg in raw_tracks
        ]
        if not sources:
            raise SmartClassError("当前课次没有可用的音频或视频轨道")
        if media_manifest.source_meta:
            source_meta.update(media_manifest.source_meta)
        source_meta["provider_id"] = provider_id
    else:
        update_import_phase(entry, "download", 1, "正在获取回放音轨地址")
        async with platform_lock:
            sources = await asyncio.to_thread(client.audio_sources, group)
    response = await local.post(WORKBENCH + "/api/course-streams", json={
        "key": group["id"], "duration": group["duration"], "config": config,
        "sources": [{k: v for k, v in source.items() if k != "url"} for source in sources],
    }, headers=headers)
    if response.status_code == 404:
        raise SmartClassError("请重启语音工作台以启用分段下载转写")
    if response.status_code != 200:
        detail = response.json().get("detail") if response.headers.get("content-type", "").startswith("application/json") else None
        raise SmartClassError(detail if isinstance(detail, str) else "分段转写任务创建失败，请检查语音工作台")
    state = response.json()
    if local_complete and not state.get('download_complete'):
        raise SmartClassError('本地音频完成标记发生变化，已保留分片，请核对后继续')
    entry.update(record_id=state["id"], directory=state["directory"])
    save_imports()
    ident = state["id"]
    if state["status"] == "completed":
        complete_import_phase(entry, "download", "回放音频已获取")
        complete_import_phase(entry, "asr", "语音转写已完成")
        if not state.get("ai_in_background") and not state.get("correction_deferred") and not (state.get("refinement") or {}).get("remaining_segments"):
            complete_import_phase(entry, "correction", "AI 精修已完成")
        else:
            update_import_phase(entry, "correction", 0, "转写已归档，AI 精修在后台继续", "running")
        return state
    local_stop = threading.Event()
    downloading = None
    next_index = state["next_index"]
    loop = asyncio.get_running_loop()

    async def send(raw, cursor):
        nonlocal next_index
        for attempt in range(3):
            try:
                r = await local.put(WORKBENCH + f"/api/course-streams/{ident}/chunks/{next_index}",
                    content=raw, headers={**headers, "Content-Type": "application/octet-stream", "X-Course-Cursor": json.dumps(cursor)})
                if r.status_code != 200:
                    raise SmartClassError("转写服务暂停接收音频；已保存分段可继续")
                next_index += 1
                return
            except httpx.HTTPError:
                if attempt == 2:
                    raise SmartClassError("本机转写连接中断，已接收分段可继续") from None
                await asyncio.sleep(1)

    def on_chunk(raw, cursor):
        future = asyncio.run_coroutine_threadsafe(send(raw, cursor), loop)
        # Short waits make cancellation responsive without losing an acknowledged block.
        from concurrent.futures import TimeoutError
        while True:
            try:
                return future.result(timeout=.5)
            except TimeoutError:
                if stop_event.is_set() or local_stop.is_set():
                    future.cancel()
                    raise SmartClassError("下载已停止，已接收音频与转写保留")

    try:
        if not state.get("download_complete"):
            source_path = Path(state["directory"]) / "课程来源.json"
            previous = read_json(source_path, {})
            # Legacy imports store decoded lengths in sources, not completed_sources.
            completed = {(str(s["video_id"]), str(s["segment_id"])): s
                         for s in previous.get("sources", []) if s.get("duration_seconds")}
            completed.update({(str(s["video_id"]), str(s["segment_id"])): s
                              for s in previous.get("completed_sources", [])})
            private_json(source_path, {**previous, **source_meta,
                "title": group["title"], "periods": group.get("periods", []),
                "sources": [{k:v for k,v in source.items() if k != "url"} for source in sources],
                "completed_sources": list(completed.values()),
            })
            def progress(part, seconds, duration):
                entry["download_detail"] = f"第 {part + 1}/{len(sources)} 节 · {seconds/60:.1f}/{duration/60:.1f} 分钟"
                value = 100 * (part + min(1, seconds / max(duration, 1))) / max(1, len(sources))
                update_import_phase(entry, "download", value, entry["download_detail"])
            resume = state.get("resume")
            async def download():
                update_import_phase(entry, "download", 0, "等待下载通道", "pending")
                async with download_slots:
                    if stop_event.is_set() or local_stop.is_set():
                        raise SmartClassError("下载已暂停，已保存进度可继续")
                    update_import_phase(entry, "download", 1, "正在并行获取回放音频")
                    return await asyncio.to_thread(stream_audio, sources, on_chunk, progress, local_stop, resume)
            downloading = asyncio.create_task(download())
        finished_input = bool(state.get("download_complete"))
        while True:
            if stop_event.is_set():
                raise SmartClassError("任务已停止；重新勾选课次可从已下载位置继续")
            if downloading and downloading.done() and not finished_input:
                try:
                    manifest = await downloading
                except Exception as exc:
                    # Download owns only the input side. Let the ASR worker
                    # commit every already accepted chunk before ending this
                    # attempt, and preserve the actual download error.
                    message = str(exc) if isinstance(exc, SmartClassError) else '音频下载中断，已接收分段继续转写，可从断点续传'
                    update_import_phase(entry, 'download', entry['phases']['download']['percent'], message, 'error')
                    r = await local.post(WORKBENCH + f'/api/course-streams/{ident}/input-interrupted',
                        json={'error': message}, headers=headers)
                    r.raise_for_status()
                    downloading = None
                else:
                    source_path = Path(state["directory"]) / "课程来源.json"
                    existing = read_json(source_path, {})
                    completed = {(str(s["video_id"]), str(s["segment_id"])): s
                                 for s in existing.get("completed_sources", [])}
                    completed.update({(str(s["video_id"]), str(s["segment_id"])): s for s in manifest})
                    private_json(source_path, {**existing, "completed_sources": list(completed.values())})
                    r = await local.post(WORKBENCH + f"/api/course-streams/{ident}/finish", json={"count": next_index}, headers=headers)
                    r.raise_for_status()
                    finished_input = True
            r = await local.get(WORKBENCH + f"/api/course-streams/{ident}")
            r.raise_for_status()
            state = r.json()
            expected = max(1, float(state.get("expected_seconds") or group["duration"]))
            download_percent = min(100, 100 * state["download_seconds"] / expected)
            asr_percent = min(100, 100 * state["asr_seconds"] / expected)
            progress_message = f"获取 {download_percent:.0f}% · 转写 {asr_percent:.0f}%"
            if "correction" in entry.get("phases", {}):
                progress_message += f" · 精修 {state['corrected_segments']}/{state['segments']} 段"
            entry.update(download_seconds=state["download_seconds"], asr_seconds=state["asr_seconds"],
                         corrected_segments=state["corrected_segments"], segments=state["segments"],
                         ai_errors=state["ai_errors"], metrics=state.get("metrics", {}),
                         message=progress_message)
            update_import_phase(
                entry,
                "download",
                100 if state.get("download_complete") else download_percent,
                f"{state['download_seconds']/60:.1f}/{expected/60:.1f} 分钟" if state["download_seconds"] or finished_input else entry["phases"]["download"]["detail"],
                "completed" if state.get("download_complete") else entry["phases"]["download"]["state"],
            )
            update_import_phase(
                entry,
                "asr",
                100 if state.get('asr_complete') or state["status"] == "completed" else asr_percent,
                '语音转写已保存 · '+str(state['segments'])+' 段' if state.get('asr_complete') else (f"{state['asr_seconds']/60:.1f} 分钟" if expected <= 0 else f"{state['asr_seconds']/60:.1f}/{expected/60:.1f} 分钟"),
                "completed" if state.get('asr_complete') or state["status"] == "completed" else "running",
            )
            if "correction" in entry.get("phases", {}):
                segment_count = int(state["segments"] or 0)
                refinement=state.get('refinement') or {}
                saved=refinement.get('saved_segments',state['corrected_segments'])
                correction_done=bool(
                    not state.get('correction_deferred') and not state.get('ai_in_background')
                    and (state['status'] == 'completed'
                         or (state.get('asr_complete') and refinement and not refinement.get('remaining_segments')))
                )
                correction_percent = 100 if correction_done else 100 * saved / max(1, segment_count)
                update_import_phase(
                    entry,
                    "correction",
                    correction_percent,
                    f"已保存 {saved}/{segment_count} 段",
                    "completed" if correction_done else ("running" if segment_count else "pending"),
                )
                verification=state.get('verification') or {}
                if verification:
                    total=int(verification.get('total') or 0);done=int(verification.get('completed') or 0)
                    update_import_phase(entry,'verification',100*done/max(1,total),
                        f"已复核 {done}/{total} 条修改"+("；继续未完成复核" if verification.get('status')=='failed' else ''),
                        'error' if verification.get('status')=='failed' else verification.get('status','pending'))
            status["message"] = f"{group['title']}：{entry['message']}"
            # The workbench task feed reads this checkpoint in another process.
            save_imports(force=False)
            if state["status"] == "completed":
                return state
            if state["status"] == "interrupted":
                raise SmartClassError(state["error"] or "分段转写中断，可重新勾选课次继续")
            # Once all audio is handed over only ASR/refinement remain; those
            # move in seconds-to-minutes steps, so poll less often.
            await asyncio.sleep(1 if not finished_input else 5)
    finally:
        local_stop.set()
        if downloading and not downloading.done():
            await asyncio.gather(downloading, return_exceptions=True)
        if state.get("status") != "completed":
            try:
                await local.post(WORKBENCH + f"/api/course-streams/{ident}/stop", headers=headers, json={"paused": bool(queue_state.get("paused"))})
            except httpx.HTTPError:
                pass


async def import_vga(group, complete, category, entry):
    from .review_materials import has_manual_material_selection, local_courseware_coverage
    from .storage import app_settings
    store = getattr(app.state, 'recording_store', None)
    ident = complete['id']
    record = store.find(ident) if store else None
    path = Path(complete['directory']) / '课程来源.json'
    manifest = read_json(path, {})
    asset = (manifest.get('vga') or {}).get('asset_id')
    coverage_receipt = {}
    try:
        if stop_event.is_set():
            raise SmartClassError('VGA 提取已暂停，可继续队列重试')
        if record is None:
            raise SmartClassError('无法读取课堂转写')
        update_import_phase(entry, 'vga', 0, '正在检查本地课件能覆盖多少课堂内容')
        save_imports()
        assessed_selection = record.metadata.get('review_material_selection')
        local_ids, ratio = await asyncio.to_thread(local_courseware_coverage, record, category, app_settings)
        if stop_event.is_set():
            raise SmartClassError('VGA 提取已暂停，可继续队列重试')
        if ratio is not None:
            coverage_receipt['local_coverage'] = round(ratio, 4)
        covered = ratio is None or ratio >= VGA_MIN_LOCAL_COVERAGE
        if not covered:
            if asset and re.fullmatch(r'[a-f0-9]{32}', str(asset)):
                try:
                    from .course_files import CourseFiles
                    CourseFiles(app_settings).file(category, asset, 'original')
                except (ValueError, OSError):
                    asset = None
            if not asset:
                update_import_phase(entry, 'vga', 0, f'本地课件约覆盖 {ratio:.0%}，正在读取课堂投屏轨道')
                save_imports()
                provider_id = str(
                    options.get('provider_id')
                    or group.get('provider_id')
                    or entry.get('provider_id')
                    or manifest.get('provider_id')
                    or 'njupt_smartclass'
                )
                if provider_id != 'njupt_smartclass':
                    if stop_event.is_set():
                        raise SmartClassError('VGA 提取已暂停，可继续队列重试')
                    provider = get_provider(provider_id)
                    if provider is None:
                        raise SmartClassError(f'未找到课程来源插件：{provider_id}')
                    try:
                        media_manifest = await asyncio.to_thread(provider.resolve_media, group, mode='audio_asr_plus_vga')
                    except ProviderError as exc:
                        raise SmartClassError(str(exc)) from exc
                    sources = [
                        seg.to_dict() if hasattr(seg, 'to_dict') else dict(seg)
                        for seg in (media_manifest.video_segments or [])
                    ]
                else:
                    async with platform_lock:
                        if stop_event.is_set():
                            raise SmartClassError('VGA 提取已暂停，可继续队列重试')
                        sources = await asyncio.to_thread(client.vga_sources, group)
                if not sources:
                    raise SmartClassError('此回放没有 VGA 轨道')
                entry['message'] = '正在从 VGA 提取课堂课件'
                update_import_phase(entry, 'vga', 0, entry['message'])
                save_imports()
                asset = await extract_courseware(sources, record, category, stop_event)

        # Use the active stream's record so a later correction save keeps the
        # material binding. If it is no longer active, reload its archive.
        if not covered or asset:
            latest = store.find(ident)
            if latest is None:
                raise SmartClassError('无法读取课堂转写')
            manager = getattr(app.state, 'course_stream_manager', None)
            stream = manager.jobs.get(ident) if manager else None
            record = stream.record if stream else latest
            # A valid manual choice would have skipped extraction. Respect a
            # newer choice saved while coverage or extraction was running.
            protected = any(has_manual_material_selection(current) and (
                covered or current.metadata.get('review_material_selection') != assessed_selection
            ) for current in (latest, record))
            if not protected:
                if not covered:
                    if has_manual_material_selection(record):
                        record.metadata.pop('review_material_selection')
                    record.metadata['review_material_ids'] = list(dict.fromkeys([*local_ids, asset]))
                    record.save_metadata()
                elif asset in (record.metadata.get('review_material_ids') or []):
                    # A later retry may now find enough original courseware.
                    record.metadata.pop('review_material_ids', None)
                    record.save_metadata()
        if covered:
            saved = {'status': 'skipped', 'reason': 'courseware_matched'}
            detail = ('已有明确的本地课件或手动选材，跳过 VGA 提取' if ratio is None else
                      f'本地课件约覆盖 {ratio:.0%} 的课堂内容，跳过 VGA 提取')
        else:
            saved = {'status': 'completed'}
            detail = 'VGA 课件 PDF 已归档' + ('，与本地课件一起使用' if local_ids else '')
        if 'warnings' in entry:
            entry['warnings'] = [warning for warning in entry['warnings'] if warning != VGA_FALLBACK_WARNING]
    except Exception as exc:
        if stop_event.is_set():
            raise SmartClassError('VGA 提取已暂停，可继续队列重试') from exc
        logging.warning('SmartClass VGA extraction failed for %s: %s', group['id'], type(exc).__name__)
        warnings = entry.setdefault('warnings', [])
        if VGA_FALLBACK_WARNING not in warnings:
            warnings.append(VGA_FALLBACK_WARNING)
        saved = {'status': 'fallback', 'warning': VGA_FALLBACK_WARNING}
        detail = VGA_FALLBACK_WARNING
    saved.update(coverage_receipt)
    if asset:
        saved['asset_id'] = asset
    entry['vga'] = saved
    complete_import_phase(entry, 'vga', detail)
    try:
        private_json(path, {**manifest, 'vga': saved})
    except OSError:
        logging.warning('Cannot save SmartClass VGA checkpoint for %s', group['id'])
    save_imports()


async def import_group_direct_video(group: dict, options: dict, entry: dict, *, import_mode: str):
    """Extract courseware PDF, MinerU OCR, and Illustrated Note directly from video without ASR."""
    from .video_pipeline import VideoContentJobSpec, VideoContentPipeline, VideoSegmentInput

    ident = group["id"]
    provider_id = str(options.get("provider_id") or group.get("provider_id") or "njupt_smartclass")
    category_hint = str(options.get("category") or group.get("course_name") or "未分类")
    want_summary = import_mode == "video_direct_no_asr" and bool(options.get("generate_summary", True))
    store = getattr(app.state, "recording_store", None)
    note_config = {
        "title": group.get("title", ""),
        "category": category_hint,
        "ai": {
            "summary_provider": options.get("summary_provider", {}),
            "correction_provider": options.get("correction_provider") or options.get("summary_provider", {}),
        },
    }

    existing_vga = entry.get("vga") if isinstance(entry.get("vga"), dict) else {}
    existing_record_id = str(entry.get("record_id") or "")
    existing_record_ready = bool(
        import_mode == "video_direct_no_asr"
        and want_summary
        and existing_vga.get("status") == "completed"
        and existing_vga.get("asset_id")
        and existing_record_id
        and (
            (store is not None and store.find(existing_record_id) is not None)
            or (entry.get("directory") and Path(str(entry["directory"])).is_dir())
        )
    )

    if existing_record_ready:
        complete_import_phase(entry, "download", "已复用已解析视频与字幕")
        complete_import_phase(entry, "vga", "已复用已提取的视频课件与课堂记录")
        record_id = existing_record_id
    else:
        update_import_phase(entry, "download", 10, "正在解析视频轨道与字幕信息")
        entry["message"] = "正在解析视频轨道与字幕信息"
        save_imports(force=False)

        subtitles = None
        source_meta: dict = {"provider_id": provider_id}
        if provider_id != "njupt_smartclass":
            provider = get_provider(provider_id)
            if provider is None:
                raise SmartClassError(f"未找到课程来源插件：{provider_id}")
            manifest = await asyncio.to_thread(provider.resolve_media, group, mode=import_mode)
            raw_segments = manifest.video_segments
            subtitles = manifest.subtitles
            if manifest.source_meta:
                source_meta.update(manifest.source_meta)
        else:
            async with platform_lock:
                if stop_event.is_set():
                    raise SmartClassError("视频提取已暂停，可继续队列重试")
                raw_segments = await asyncio.to_thread(client.vga_sources, group)
                if not raw_segments:
                    raw_segments = await asyncio.to_thread(client.audio_sources, group)

        if not raw_segments:
            raise SmartClassError("当前课次没有可用于提取内容的视频轨道")

        video_segments = [
            VideoSegmentInput.from_any(seg.to_dict() if hasattr(seg, "to_dict") else seg)
            for seg in raw_segments
        ]
        source_meta["sources"] = [
            seg.to_dict() if hasattr(seg, "to_dict") else dict(seg) for seg in raw_segments
        ]
        complete_import_phase(entry, "download", "视频流与字幕信息已就绪")
        update_import_phase(entry, "vga", 5, "正在直接从视频提取课件与文字")
        entry["message"] = "正在直接从视频提取课件与文字"
        save_imports()

        extraction_mode = (
            "slides_pdf_only"
            if import_mode == "slides_only"
            else ("direct_note" if want_summary else "slides_ocr_pdf")
        )
        transcript_mode = "subtitles" if subtitles else "none"

        spec = VideoContentJobSpec(
            provider_id=provider_id,
            category=category_hint,
            title=str(group.get("title") or "视频课堂"),
            video_segments=video_segments,
            extraction_mode=extraction_mode,
            filter_enabled=True,
            keep_homework=True,
            emphasis_enabled=bool(subtitles),
            transcript_mode=transcript_mode,
            external_transcript=subtitles,
            recording_id=entry.get("record_id"),
            course_time={
                "start": str(group.get("start") or ""),
                "end": str(group.get("stop") or ""),
            },
            source_metadata=source_meta,
            note_config=note_config,
        )

        course_file_api = getattr(app.state, "course_file_api", None)

        async def _trigger_conversion(cat: str, aid: str) -> None:
            if course_file_api is not None:
                auto = getattr(course_file_api, "auto", None)
                if auto is not None:
                    auto.request(cat, aid)
                    if not auto.enabled():
                        from .courseware_auto import env_disabled
                        if not env_disabled():
                            await course_file_api.start_conversion(cat, aid)
                    return
                await course_file_api.start_conversion(cat, aid)
                return
            async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), trust_env=False) as local:
                resp = await local.post(
                    WORKBENCH + f"/api/course-files/{aid}/convert",
                    json={"category": cat},
                    headers={"Origin": WORKBENCH, "X-SonaLore-Client": "course-files"},
                )
                resp.raise_for_status()

        pipeline = VideoContentPipeline(recording_store=store, convert_callback=_trigger_conversion)
        result = await pipeline.run(
            spec,
            stop=stop_event,
            progress=lambda pct, stg: update_import_phase(entry, "vga", pct, stg),
            run_note_inline=False,
        )

        entry["category"] = category_hint
        entry["vga"] = {
            "status": "completed",
            "asset_id": result.asset_id,
            "pages": result.pages,
            "conversion_started": result.conversion_started,
        }
        complete_import_phase(entry, "vga", f"已提取 {result.pages} 页视频课件 PDF")
        if result.recording_id:
            entry["record_id"] = result.recording_id
        if result.record_directory:
            entry["directory"] = result.record_directory
        record_id = result.recording_id

    entry["import_mode"] = import_mode

    if want_summary and record_id and options.get("summary_provider", {}).get("model"):
        update_import_phase(entry, "summary", 10, "正在提交图文笔记生成任务")
        entry["message"] = "正在根据视频课件直接生成图文笔记"
        save_imports()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15), trust_env=False) as local:
                summary_body = {
                    "config": note_config,
                    "regenerate": False,
                    "preserve_review_materials": True,
                    "material_coverage": "selected_files",
                    "summary_system_prompt": options.get("summary_system_prompt", ""),
                    "abstract_system_prompt": options.get("abstract_system_prompt", ""),
                }
                resp = await local.post(
                    WORKBENCH + f"/api/recordings/{record_id}/summary-jobs",
                    json=summary_body,
                    headers={"Origin": WORKBENCH},
                )
                resp.raise_for_status()
            update_import_phase(entry, "summary", 20, "视频图文笔记已提交到后台", "running")
        except httpx.HTTPError:
            entry.update(
                state="interrupted",
                summary_generated=False,
                message="课件与课堂记录已归档，笔记提交尚未确认；可在任务中心重试此课次",
            )
            update_import_phase(entry, "summary", 0, entry["message"], "error")
            save_imports()
            raise SmartClassError(entry["message"]) from None
    elif "summary" in entry.get("phases", {}):
        complete_import_phase(entry, "summary", "视频课程记录与课件已就绪")

    if import_mode == "slides_only":
        done_message = "已直接从视频提取 PDF 课件"
    elif record_id:
        done_message = "已直接从视频提取课件与课堂记录（未转写语音）"
    else:
        done_message = "已直接从视频提取课件并提交文字识别（未生成课堂记录）"

    entry.update(
        state="completed",
        summary_generated=False,
        progress=100,
        message=done_message,
    )
    save_imports()


async def import_group(group: dict, run_options: dict | None = None):
    options = run_options if run_options is not None else globals()["options"]
    provider_id = str(options.get("provider_id") or group.get("provider_id") or "njupt_smartclass")
    import_mode = str(options.get("import_mode") or group.get("import_mode") or "audio_asr_plus_vga")
    vga_enabled = options.get('vga_extract', True)
    ident = group["id"]
    entry = imports.setdefault(ident, {"id": ident, "title": group["title"]})
    if provider_id != "njupt_smartclass":
        entry["provider_id"] = provider_id
    entry.update(state="running", message="准备回放", progress=0, video_ids=video_ids(group))
    begin_import_progress(entry, options)
    save_imports()
    if import_mode in ("video_direct_no_asr", "slides_only"):
        await import_group_direct_video(group, options, entry, import_mode=import_mode)
        return
    directory = STATE_DIR / "audio" / ident
    audio_path = directory / "joined.flac"
    manifest_path = directory / "source.json"
    filename = f"smartclass_{ident}.flac"
    async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15), trust_env=False) as local:
        library_response = await local.get(WORKBENCH + "/api/library")
        if library_response.status_code != 200:
            raise SmartClassError("语音工作台未启动，请先启动 SonaLore")
        library = library_response.json()
        records = library.get("records", [])
        record = next((r for r in records if r.get("id") == entry.get("record_id") or r.get("source_filename") == filename), None)
        if record is None and entry.get("record_id"):
            # List pagination must not turn a note retry into another ASR job.
            response = await local.get(WORKBENCH + f"/api/recordings/{entry['record_id']}")
            response.raise_for_status()
            record = response.json().get("session") or {}
            if record.get("id") != entry["record_id"]:
                raise SmartClassError("暂时无法定位已归档的转写，已保留课次供重试")
        if record and record.get("status") == "completed" and (entry.get("summary_generated") or not options.get("generate_summary", True)) and not vga_enabled:
            complete_import_progress(entry)
            entry.update(state="completed", message="课次已经归档，已跳过重复处理", progress=100)
            save_imports()
            return
        category = category_for(group["course_name"], library.get("category_profiles", {}))
        entry["category"] = category
        profile = library.get("category_profiles", {}).get(category, {})
        config = {"title": group["title"], "category": category, "language": "", "translation": "off",
                  "course_time": {'start': group.get('start', ''), 'end': group.get('stop', '')},
                  "generate_summary": options.get("generate_summary", True),
                  "ai_correction": options.get("ai_correction", True), "context": profile.get("asr_prompt", group["course_name"]),
                  "terminology": profile.get("terminology", []), "asr_params": profile.get("asr_params", {}),
                  "ai": {"summary_provider": options.get("summary_provider", {}),
                         "correction_provider": options.get("correction_provider") or options.get("summary_provider", {}),
                         "system_prompt": profile.get("ai_system_prompt", "")}}
        if group["duration"] > 7200:
            raise SmartClassError("两节回放合计超过 2 小时，超出现有文件转写上限")
        if options.get("generate_summary", True) and not options.get("summary_provider", {}).get("model"):
            raise SmartClassError("请在笔记设置中填写 AI 模型，或从语音工作台的课程回放入口同步设置")
        if record and record.get("status") == "completed":
            # The library list intentionally omits the directory and large
            # transcript. A resumed, already-transcribed lesson still needs
            # its full identity to publish the note; never transcribe again.
            response = await local.get(WORKBENCH + f"/api/recordings/{record['id']}")
            response.raise_for_status()
            complete = response.json().get("session") or {}
            if complete.get("id") != record["id"] or not complete.get("directory"):
                raise SmartClassError("原转写已保留，但无法核对课堂保存位置；请刷新后继续")
            entry["record_id"] = record["id"]
            complete_import_phase(entry, "download", "回放音频已获取")
            complete_import_phase(entry, "asr", "语音转写已完成")
            complete_import_phase(entry, "correction", "AI 精修已完成")
        elif (not record and not (audio_path.exists() and manifest_path.exists())) or (record and record.get("course_stream")):
            complete = await import_stream(local, group, config, entry)
        elif record:
            entry.update(message="继续已有转写", record_id=record["id"])
            complete = await consume_stream(local, f"/api/recordings/{record['id']}/resume", entry, json=config)
        else:
            if not audio_path.exists() or not manifest_path.exists():
                directory.mkdir(parents=True, exist_ok=True)
                if shutil.disk_usage(directory).free < 1024**3:
                    raise SmartClassError("磁盘剩余空间不足 1 GB，请先清理空间")
                fallback_meta: dict = {}
                if provider_id != "njupt_smartclass":
                    provider = get_provider(provider_id)
                    if provider is None:
                        raise SmartClassError(f"未找到课程来源插件：{provider_id}")
                    try:
                        media_manifest = await asyncio.to_thread(provider.resolve_media, group, mode="audio_asr_plus_vga")
                    except ProviderError as exc:
                        raise SmartClassError(str(exc)) from exc
                    raw_tracks = media_manifest.audio_segments or media_manifest.video_segments
                    sources = [
                        seg.to_dict() if hasattr(seg, "to_dict") else dict(seg)
                        for seg in raw_tracks
                    ]
                    if media_manifest.source_meta:
                        fallback_meta.update(media_manifest.source_meta)
                    fallback_meta["provider_id"] = provider_id
                else:
                    async with platform_lock:
                        sources = await asyncio.to_thread(client.audio_sources, group)
                def progress(part, seconds, duration):
                    value = 100 * (part + min(1, seconds / max(duration, 1))) / len(sources)
                    detail = f"第 {part + 1}/{len(sources)} 节 · 已获取 {seconds / 60:.1f} 分钟"
                    entry.update(message=f"获取回放音频 · {detail}")
                    update_import_phase(entry, "download", value, detail)
                    status["message"] = f"{group['title']}：{entry['message']}"
                manifest = await asyncio.to_thread(extract_audio, sources, audio_path, progress, stop_event)
                private_json(manifest_path, {**fallback_meta, "title": group["title"], "periods": group.get("periods", []), "sources": manifest})
            complete_import_phase(entry, "download", "回放音频已获取并合并")
            update_import_phase(entry, "asr", 1, "音频已就绪，正在启动本地转写")
            entry.update(message="音频拼接完成，正在文件转写")
            with audio_path.open("rb") as source:
                complete = await consume_stream(local, "/api/transcribe-file", entry,
                    files={"file": (filename, source, "audio/flac")}, data={"config_json": json.dumps(config)})
        entry.update(record_id=complete["id"], directory=complete["directory"])
        complete_import_phase(entry, "download", "回放音频已获取")
        complete_import_phase(entry, "asr", "语音转写已完成")
        stream_state = complete.get('course_stream')
        stream_state = stream_state if isinstance(stream_state, dict) else {}
        correction_deferred = bool(complete.get("correction_deferred") or complete.get('ai_in_background')
                                   or stream_state.get('correction_deferred') or stream_state.get('ai_in_background'))
        refinement = complete.get("refinement") or {}
        store = getattr(app.state, 'recording_store', None)
        saved_record = store.find(complete['id']) if store else None
        if saved_record is not None:
            from .refinement import saved_progress
            refinement = saved_progress(saved_record)
        if not correction_deferred and not refinement.get("remaining_segments"):
            complete_import_phase(entry, "correction", "首轮文字修正已保存")
            complete_import_phase(entry, "verification", "独立文字复核已完成")
        else:
            percent = 100 * refinement.get('saved_segments', 0) / max(1, refinement.get('total_segments', 0))
            update_import_phase(entry, "correction", percent, "转写已归档，AI 精修在后台继续", "running")
            entry["message"] = "转写已归档，AI 精修在后台继续"
        if manifest_path.exists():
            target = Path(complete["directory"]) / "课程来源.json"
            private_json(target, {**read_json(target, {}), **read_json(manifest_path, {})})
        if vga_enabled:
            await import_vga(group, complete, category, entry)
        entry.update(state="running", message="转写已归档，AI 精修在后台继续" if correction_deferred else "音频与转写已归档")
        save_imports()
        if options.get("generate_summary", True):
            update_import_phase(entry, "summary", 1, "正在提交课堂笔记任务")
            entry.update(message="正在生成整堂课笔记")
            save_imports()
            try:
                summary_body = {
                    "config": config,
                    "regenerate": False,
                    "summary_system_prompt": options.get("summary_system_prompt", ""),
                    "abstract_system_prompt": options.get("abstract_system_prompt", ""),
                }
                if vga_enabled and (entry.get("vga") or {}).get("status") == "completed":
                    summary_body["preserve_review_materials"] = True
                response = await local.post(WORKBENCH + f"/api/recordings/{complete['id']}/summary-jobs", json=summary_body)
                response.raise_for_status()
            except httpx.HTTPError:
                # A failure of this optional task does not undo ASR completion
                # or consume a course-ingestion slot indefinitely.
                entry.update(state="interrupted", summary_generated=False, message="转写已归档，笔记提交尚未确认；可在任务中心重试此课次")
                update_import_phase(entry, "summary", 0, entry["message"], "error")
                save_imports()
                raise SmartClassError(entry["message"]) from None
            else:
                # Note generation owns its own durable task. Do not make the
                # course queue wait for a model request that may take minutes
                # or become stuck; the task center and reconciliation observe
                # its progress independently.
                update_import_phase(entry, "summary", 1, "课堂笔记已提交到后台", "running")
                entry.update(message="转写已归档，课堂笔记在后台生成")
                save_imports()
        generated = bool(options.get("generate_summary", True))
        if not generated and not correction_deferred:
            complete_import_progress(entry)
            entry['message'] = '已归档合并音频与逐字稿'
        entry.update(state="completed", summary_generated=False,
                     bundle=WORKBENCH + f"/api/recordings/{complete['id']}/download/bundle",
                     summary=WORKBENCH + f"/api/recordings/{complete['id']}/download/ai-summary" if generated else "")
        save_imports()
        # The workbench owns an AAC copy now; clear this importer-owned temporary audio.
        audio_path.unlink(missing_ok=True)


class Selection(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=30)
    group_ids: list[str] = Field(default_factory=list, max_length=30)
    course: str | None = ""
    account: str | None = ""
    provider_id: str | None = ""
    import_mode: str | None = ""
    category: str | None = ""
    lessons: list[dict] = Field(default_factory=list)


@app.post('/api/queue/remove')
async def remove_queue_items(data: Selection):
    """Remove selected idle queue entries, keeping lesson files and import history."""
    wanted = set(data.ids)
    selected = [item for item in queue_state['items'] if item['group']['id'] in wanted]
    if any(item.get('state') in {'queued', 'running'} for item in selected):
        raise HTTPException(409, '课次仍在运行或排队，请先暂停该任务')
    if not selected:
        return {'removed': [], 'queue': queue_view()}
    receipt_path = STATE_DIR / 'removed-queue-items.json'
    receipts = read_json(receipt_path, {'items': []})
    receipts['items'].append({'removed_at': time.time(), 'entries': selected})
    private_json(receipt_path, receipts)
    previous = queue_state['items']
    queue_state['items'] = [item for item in previous if item['group']['id'] not in wanted]
    try:
        save_queue()
    except BaseException:
        queue_state['items'] = previous
        raise
    return {'removed': [item['group']['id'] for item in selected], 'queue': queue_view()}


async def run_queue(*, retry_interrupted=True):
    """Keep a bounded pipeline alive, including selections appended during a run."""
    active = {}
    for item in queue_state["items"]:
        if retry_interrupted and item["state"] == "interrupted":
            item["state"] = "queued"

    async def execute(item):
        group = item["group"]
        try:
            if item.get("resolve_lesson"):
                if group["course_key"] not in course_rows:
                    await load_courses()
                fresh = await load_course_groups(group["course_key"])
                match = next((g for g in fresh if g["id"] == group["id"]), None)
                if not match:
                    raise SmartClassError("学校暂未返回这节回放，可稍后重试")
                group = item["group"] = match
                item.pop("resolve_lesson")
                save_queue()
            await import_group(group, item["options"])
            item["state"] = "completed"
            for hook in import_completed_hooks:
                try:
                    hook(imports.get(group["id"]) or {})
                except Exception:
                    pass
        except (Exception, asyncio.CancelledError) as exc:
            item["state"] = "paused" if queue_state.get("paused") else "interrupted"
            if isinstance(exc, HTTPException) and isinstance(exc.detail, str) and exc.detail.strip():
                message = exc.detail.strip()
            elif isinstance(exc, (SmartClassError, ProviderError, ValueError)) and str(exc).strip():
                message = str(exc).strip()
            else:
                message = "网络或本机服务中断，已保存进度，可继续"
            import_entry = imports.setdefault(group["id"], {"id": group["id"], "title": group["title"]})
            phase_state = "paused" if queue_state.get("paused") else "error"
            for phase in import_entry.get("phases", {}).values():
                if phase.get("state") == "running":
                    phase.update(state=phase_state, detail=message)
            import_entry.update(state=item["state"], message=message)
            save_imports()
            if isinstance(exc, asyncio.CancelledError):
                save_queue()
                raise
        finally:
            save_queue()
            queue_wakeup.set()

    status.update(state="running", message="准备继续已提交的课次…")
    try:
        while True:
            queue_wakeup.clear()
            for task in tuple(active):
                if task.done():
                    active.pop(task)
                    await task
            stopping = stop_event.is_set() or queue_state.get("paused")
            if not stopping:
                admitted = False
                active_videos = {video for item in active.values() for video in video_ids(item["group"])}
                for item in queue_state["items"]:
                    if len(active) >= PIPELINE_CONCURRENCY:
                        break
                    if item["state"] != "queued":
                        continue
                    sources = set(video_ids(item["group"]))
                    if sources & active_videos:
                        continue
                    item["state"] = "running"
                    active[asyncio.create_task(execute(item))] = item
                    active_videos.update(sources)
                    admitted = True
                if admitted:
                    save_queue()
            if not active:
                break
            pending = sum(item["state"] == "queued" for item in queue_state["items"])
            status.update(state="running", message="正在暂停队列，保存各课次进度…" if stopping else
                          f"流水线处理中：{len(active)} 个课次 · 等待 {pending} 个；可以继续添加课次")
            # Wake on appended work or completion. A short timeout also observes stop.
            try:
                await asyncio.wait_for(queue_wakeup.wait(), .5)
            except TimeoutError:
                pass
    finally:
        if active:
            stop_event.set()
            await asyncio.gather(*active, return_exceptions=True)
    remaining = queue_view()["remaining"]
    if remaining:
        failed_msg = next(
            (
                f"{item['title']}：{item['message']}"
                for item in queue_view()["items"]
                if item.get("state") == "interrupted" and item.get("message")
            ),
            "",
        )
        summary_msg = (
            f"还有 {remaining} 项已保存，可点击继续队列（{failed_msg}）"
            if failed_msg
            else f"还有 {remaining} 项已保存，可点击继续队列"
        )
        status.update(state="connected", message=summary_msg)
    else:
        status.update(state="connected", message="回放导入已结束，后续笔记进度见任务中心")


@app.post("/api/import")
async def start_import(data: Selection):
    global job
    if data.lessons:
        for lesson in data.lessons:
            if isinstance(lesson, dict) and lesson.get("id"):
                if data.category:
                    lesson["course_name"] = data.category
                if data.provider_id:
                    lesson["provider_id"] = data.provider_id
                group_rows[str(lesson["id"])] = lesson
        if not data.ids:
            data.ids = [str(l["id"]) for l in data.lessons if isinstance(l, dict) and l.get("id")]
    if not data.ids and data.group_ids:
        data.ids = list(data.group_ids)
    if not data.ids:
        raise HTTPException(400, "请先选择要导入的课次")

    def queue_owner():
        return queue_state.get("owner") or client.username

    owner = queue_owner()
    if data.account and data.account != owner:
        raise HTTPException(409, "账号已切换，请刷新后选择该账号的课次")
    journal = queue_state
    cached = read_json(selection_index_path(owner, data.course), {}) if owner and data.course else {}
    def selected(ident):
        group = group_rows.get(ident)
        if group and (not data.course or group.get("course_key") == data.course):
            return group
        return cached.get(ident)

    if any(not selected(ident) for ident in data.ids) and status.get("identity"):
        keys = [data.course] if data.course in course_rows else ([] if data.course else list(course_rows))
        for key in keys:
            try:
                await load_course_groups(key)
            except (SmartClassError, httpx.HTTPError, ValueError):
                continue
            if all(selected(ident) for ident in data.ids):
                break
    if journal is not queue_state or owner != queue_owner():
        raise HTTPException(409, "账号已切换，请刷新后重新选择")
    if any(not selected(ident) for ident in data.ids):
        raise HTTPException(400, "课次列表已更新，请重新选择")
    is_external_provider = bool(data.provider_id and data.provider_id != "njupt_smartclass") or any(
        (selected(ident) or {}).get("provider_id", "njupt_smartclass") != "njupt_smartclass"
        for ident in data.ids
    )
    running = bool(job and not job.done())
    deferred = ((not status.get("identity") and not is_external_provider)
                or running and (status.get("state") != "running" or stop_event.is_set()))
    state = ("paused" if queue_state.get("paused") else "interrupted") if deferred else "queued"
    message = "已保存课次，等待连接或恢复队列，可在任务中心重试" if deferred else "已加入入库队列"
    added = []
    for ident in dict.fromkeys(data.ids):
        item = next((i for i in queue_state["items"] if i["group"]["id"] == ident), None)
        # HTTP retries and overlapping selections must not reset a live task.
        if item and item["state"] in {"queued", "running"}:
            continue
        if item and item["state"] == "completed":
            prev_entry = imports.get(ident, {})
            prev_mode = (item.get("options") or {}).get("import_mode") or prev_entry.get("import_mode") or "audio_asr_plus_vga"
            next_mode = data.import_mode or options.get("import_mode") or "audio_asr_plus_vga"
            prev_has_record = bool(prev_entry.get("record_id"))
            upgrading = (
                prev_mode in {"slides_only", "video_direct_no_asr"}
                and not prev_has_record
                and next_mode != "slides_only"
            )
            if not upgrading:
                continue
        group = selected(ident)
        if item is None:
            item = {"group": json.loads(json.dumps(group))}
            queue_state["items"].append(item)
        if not item["group"].get("videos") and (item["group"].get("provider_id") or data.provider_id or "njupt_smartclass") == "njupt_smartclass":
            item["resolve_lesson"] = True
        item_opts = item.get("options") or json.loads(json.dumps(options))
        if data.import_mode:
            item_opts = {**item_opts, "import_mode": data.import_mode}
        if data.provider_id:
            item_opts = {**item_opts, "provider_id": data.provider_id}
        if data.category:
            item_opts = {**item_opts, "category": data.category}
        item.update(state=state, options=item_opts)
        entry = imports.setdefault(ident, {"id": ident, "title": group["title"]})
        entry.update(state=state, message=message)
        if group.get("videos"):
            entry["video_ids"] = video_ids(group)
        added.append(ident)
    if not added:
        return {"started": False, "already_queued": True, "added": []}
    if not deferred:
        queue_state["paused"] = False
        queue_state.pop("paused_reason", None)
    pending_cache.clear()
    save_queue()
    save_imports()
    if deferred:
        return {"started": False, "deferred": True, "added": added, "message": message}
    stop_event.clear()
    status.update(state="running", message="选中课次已加入队列")
    queue_wakeup.set()
    if not running:
        job = asyncio.create_task(run_queue(retry_interrupted=False))
    return {"started": True, "added": added}


@app.post("/api/resume")
async def resume_queue(lesson_id: str = ""):
    global job
    if job and not job.done() and stop_event.is_set():
        await asyncio.wait({job}, timeout=3)
    owner = queue_state.get("owner")
    if owner and owner != (client.username or SavedAccounts(STATE_DIR).preferred):
        raise HTTPException(409, "请先登录此队列所属的账号")
    items = [item for item in queue_state["items"] if not lesson_id or item["group"]["id"] == lesson_id]
    if lesson_id and not items:
        raise HTTPException(404, "未找到该课次")
    if lesson_id and items[0]["state"] in {"completed", "running", "queued"}:
        return {"started": False, "state": items[0]["state"]}
    append_to_runner = (lesson_id and job and not job.done() and status.get("state") == "running"
                        and not stop_event.is_set() and not queue_state.get("paused"))
    if not append_to_runner:
        check_idle()
    if not lesson_id:
        # Place paused/queued items ahead of previously interrupted items so a
        # repeatedly failing first lesson does not block later lessons on resume.
        completed_items = [i for i in queue_state["items"] if i["state"] == "completed"]
        fresh_items = [i for i in queue_state["items"] if i["state"] not in {"completed", "interrupted"}]
        interrupted_items = [i for i in queue_state["items"] if i["state"] == "interrupted"]
        queue_state["items"] = completed_items + fresh_items + interrupted_items
        items = fresh_items + interrupted_items
    for item in items:
        if item["state"] != "completed":
            item["state"] = "queued"
    if append_to_runner:
        save_queue()
        queue_wakeup.set()
        return {"started": True}
    queue_state["paused"] = False
    queue_state.pop("paused_reason", None)
    save_queue()
    stop_event.clear()
    status.update(state="running", message="正在继续已保存队列")
    needs_njupt_login = any(
        ((item.get("options") or {}).get("provider_id")
         or (item.get("group") or {}).get("provider_id")
         or "njupt_smartclass") == "njupt_smartclass"
        for item in queue_state["items"]
        if item.get("state") != "completed"
    )
    async def resume_saved():
        # A service restart clears memory, not the saved account. Restore it
        # here as well as on startup, without asking the user to log in again.
        if needs_njupt_login and (not status.get("identity") or not status.get("authenticated", True)):
            status.update(session_check="checking", message="正在使用已保存账号恢复课程连接…")
            try:
                async with platform_lock:
                    identity = await asyncio.to_thread(client.ensure_login)
                status.update(identity=identity, authenticated=True, session_check="ready")
                status.pop("connection_warning", None)
            except (SmartClassError, httpx.HTTPError) as exc:
                message = connection_error(exc, client.last_stage) if isinstance(exc, httpx.HTTPError) else str(exc)
                status.update(authenticated=False, session_check="error", connection_warning=message)
                # Already saved audio/transcripts do not depend on the portal.
                # Any remaining downloads retain their own truthful failure.
        if not stop_event.is_set() and not queue_state.get("paused"):
            try:
                await reconcile_imports()
            except (httpx.HTTPError, ValueError):
                pass
            await run_queue(retry_interrupted=not lesson_id)
    job = asyncio.create_task(resume_saved())
    return {"started": True}


@app.post("/api/stop")
async def stop(reason="user"):
    # A service stop must not turn a pause the user chose into one that the
    # next startup lifts on its own; only a user pause may replace a reason.
    if reason == "user" or not queue_state.get("paused"):
        queue_state["paused_reason"] = reason
    queue_state["paused"] = True
    for item in queue_state["items"]:
        if item["state"] in {"queued", "running", "interrupted"}:
            if item["state"] != "running":
                entry = imports.get(item["group"]["id"])
                if entry:
                    entry.update(state="paused", message="队列已暂停，可继续已保存进度")
            item["state"] = "paused"
    save_queue()
    save_imports()
    stop_event.set()
    queue_wakeup.set()
    return {"stopping": True, "paused": True}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("SONALORE_PORT", "8765")), access_log=False)
