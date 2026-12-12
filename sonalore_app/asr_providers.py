"""Pluggable ASR provider settings, credentials, and online transcription clients."""
from __future__ import annotations

import copy
import io
import json
import wave
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Body, HTTPException

from .durable import atomic_json
from .lazy import lazy_module
from .model_setup import backend_info, model_path as default_model_path, weights_ready
from .paths import PRIVATE_ROOT
from .settings import SAMPLE_RATE

np = lazy_module("numpy")

VALID_PROVIDERS = ("local", "openai_api", "custom_api")

DEFAULT_ASR_PROVIDER_SETTINGS: dict[str, Any] = {
    "provider": "local",
    "local_model_path": "",
    "fallback_to_local": False,
    "openai_api": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini-transcribe",
        "timeout_seconds": 120,
        "extra_fields": {},
    },
    "custom_api": {
        "endpoint": "",
        "model": "",
        "auth_header": "Authorization",
        "auth_prefix": "Bearer ",
        "timeout_seconds": 120,
    },
}

ASR_PRESETS: list[dict[str, Any]] = [
    {
        "id": "local_qwen3_asr",
        "label": "本机 Qwen3-ASR 1.7B (默认)",
        "provider": "local",
        "description": "Apple Silicon MLX / NVIDIA CUDA 本地离线转写",
    },
    {
        "id": "openai_gpt4o_mini_transcribe",
        "label": "OpenAI GPT-4o Mini Transcribe",
        "provider": "openai_api",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini-transcribe",
    },
    {
        "id": "openai_gpt4o_transcribe",
        "label": "OpenAI GPT-4o Transcribe",
        "provider": "openai_api",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-transcribe",
    },
    {
        "id": "openai_whisper_1",
        "label": "OpenAI Whisper-1",
        "provider": "openai_api",
        "base_url": "https://api.openai.com/v1",
        "model": "whisper-1",
    },
    {
        "id": "siliconflow_sensevoice",
        "label": "SiliconFlow SenseVoiceSmall",
        "provider": "openai_api",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "FunAudioLLM/SenseVoiceSmall",
    },
    {
        "id": "dashscope_paraformer",
        "label": "DashScope / 百炼语音转写",
        "provider": "openai_api",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "paraformer-v2",
    },
    {
        "id": "groq_whisper",
        "label": "Groq Whisper Large v3 Turbo",
        "provider": "openai_api",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "whisper-large-v3-turbo",
    },
    {
        "id": "custom_webhook",
        "label": "自定义 ASR Webhook / 插件服务",
        "provider": "custom_api",
        "endpoint": "http://127.0.0.1:9000/asr",
    },
]


def settings_file_path() -> Path:
    from . import paths
    return paths.PRIVATE_ROOT / "asr-settings.json"


def secrets_file_path() -> Path:
    from . import paths
    return paths.PRIVATE_ROOT / "asr-secrets.json"


def mask_api_key(api_key: str | None) -> str:
    key = str(api_key or "").strip()
    if not key:
        return ""
    if len(key) <= 6:
        return "***"
    if len(key) <= 10:
        return f"{key[:2]}...{key[-2:]}"
    return f"{key[:3]}...{key[-4:]}"


def _redact_secret(message: str, api_key: str | None) -> str:
    text = str(message or "")
    secret = str(api_key or "").strip()
    if secret and len(secret) >= 4 and secret in text:
        text = text.replace(secret, mask_api_key(secret))
    return text


def _validate_http_url(url: str, field_label: str) -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        raise ValueError(f"{field_label}不能为空")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError(f"{field_label}必须是有效的 HTTP/HTTPS 地址")
    return cleaned


def _normalize_openai_base_url(url: str) -> str:
    cleaned = _validate_http_url(url, "OpenAI 兼容接口地址").rstrip("/")
    if cleaned.endswith("/audio/transcriptions"):
        cleaned = cleaned[: -len("/audio/transcriptions")].rstrip("/")
    return cleaned


def _normalize_timeout(value: Any, default: int = 120) -> int:
    if value is None or value == "":
        return default
    try:
        seconds = int(float(value))
    except (TypeError, ValueError) as exc:
        raise ValueError("超时时间必须是数字") from exc
    return max(5, min(seconds, 600))


def _read_json_dict(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def get_asr_secrets() -> dict[str, str]:
    raw = _read_json_dict(secrets_file_path())
    result: dict[str, str] = {}
    for key in ("openai_api", "custom_api"):
        val = raw.get(key)
        if isinstance(val, dict):
            api_key = str(val.get("api_key") or "").strip()
        elif isinstance(val, str):
            api_key = val.strip()
        else:
            api_key = ""
        if api_key:
            result[key] = api_key
    return result


def get_asr_api_key(provider: str) -> str:
    return get_asr_secrets().get(provider, "")


def normalize_asr_settings(raw: dict[str, Any] | None, current: dict[str, Any] | None = None) -> dict[str, Any]:
    base = copy.deepcopy(current if isinstance(current, dict) else DEFAULT_ASR_PROVIDER_SETTINGS)
    if not isinstance(raw, dict):
        raise ValueError("ASR 设置格式无效")
    payload = raw.get("settings") if isinstance(raw.get("settings"), dict) else raw

    provider = str(payload.get("provider", base.get("provider", "local")) or "local").strip()
    if provider not in VALID_PROVIDERS:
        raise ValueError(f"不支持的语音转写引擎类型：{provider}")

    local_model_path = str(
        payload.get("local_model_path", base.get("local_model_path", "")) or ""
    ).strip()
    fallback_to_local = bool(
        payload.get("fallback_to_local", base.get("fallback_to_local", False))
    )

    base_openai = base.get("openai_api") if isinstance(base.get("openai_api"), dict) else {}
    raw_openai = payload.get("openai_api") if isinstance(payload.get("openai_api"), dict) else {}
    openai_base_url = str(
        raw_openai.get("base_url", base_openai.get("base_url", DEFAULT_ASR_PROVIDER_SETTINGS["openai_api"]["base_url"]))
        or DEFAULT_ASR_PROVIDER_SETTINGS["openai_api"]["base_url"]
    ).strip()
    openai_base_url = _normalize_openai_base_url(openai_base_url)
    openai_model = str(
        raw_openai.get("model", base_openai.get("model", DEFAULT_ASR_PROVIDER_SETTINGS["openai_api"]["model"]))
        or DEFAULT_ASR_PROVIDER_SETTINGS["openai_api"]["model"]
    ).strip()
    if not openai_model:
        raise ValueError("OpenAI 兼容语音转写模型名称不能为空")
    openai_timeout = _normalize_timeout(
        raw_openai.get("timeout_seconds", base_openai.get("timeout_seconds", 120)), 120
    )
    raw_extra = raw_openai.get("extra_fields", base_openai.get("extra_fields", {}))
    if raw_extra is None:
        raw_extra = {}
    if not isinstance(raw_extra, dict):
        raise ValueError("extra_fields 必须是键值对象")
    extra_fields = {
        str(k).strip(): v
        for k, v in raw_extra.items()
        if str(k).strip() and v is not None and isinstance(v, (str, int, float, bool))
    }

    base_custom = base.get("custom_api") if isinstance(base.get("custom_api"), dict) else {}
    raw_custom = payload.get("custom_api") if isinstance(payload.get("custom_api"), dict) else {}
    custom_endpoint = str(
        raw_custom.get("endpoint", base_custom.get("endpoint", "")) or ""
    ).strip()
    if custom_endpoint or provider == "custom_api":
        custom_endpoint = _validate_http_url(custom_endpoint, "自定义 ASR 接口地址")
    custom_model = str(raw_custom.get("model", base_custom.get("model", "")) or "").strip()
    custom_auth_header = str(
        raw_custom.get("auth_header", base_custom.get("auth_header", "Authorization")) or "Authorization"
    ).strip()
    raw_prefix = raw_custom.get("auth_prefix", base_custom.get("auth_prefix", "Bearer "))
    custom_auth_prefix = "Bearer " if raw_prefix is None else str(raw_prefix)
    custom_timeout = _normalize_timeout(
        raw_custom.get("timeout_seconds", base_custom.get("timeout_seconds", 120)), 120
    )

    return {
        "provider": provider,
        "local_model_path": local_model_path,
        "fallback_to_local": fallback_to_local,
        "openai_api": {
            "base_url": openai_base_url,
            "model": openai_model,
            "timeout_seconds": openai_timeout,
            "extra_fields": extra_fields,
        },
        "custom_api": {
            "endpoint": custom_endpoint,
            "model": custom_model,
            "auth_header": custom_auth_header,
            "auth_prefix": custom_auth_prefix,
            "timeout_seconds": custom_timeout,
        },
    }


def get_asr_settings() -> dict[str, Any]:
    path = settings_file_path()
    if not path.exists():
        return copy.deepcopy(DEFAULT_ASR_PROVIDER_SETTINGS)
    raw = _read_json_dict(path)
    if not raw:
        return copy.deepcopy(DEFAULT_ASR_PROVIDER_SETTINGS)
    try:
        return normalize_asr_settings(raw)
    except ValueError:
        return copy.deepcopy(DEFAULT_ASR_PROVIDER_SETTINGS)


def _extract_secret_updates(
    raw: dict[str, Any], existing_secrets: dict[str, str]
) -> dict[str, str]:
    payload = raw.get("settings") if isinstance(raw.get("settings"), dict) else raw
    updated = dict(existing_secrets)

    for section_key, top_key in (("openai_api", "openai_api_key"), ("custom_api", "custom_api_key")):
        section = payload.get(section_key) if isinstance(payload.get(section_key), dict) else {}
        if section.get("clear_api_key") or payload.get(f"clear_{top_key}"):
            updated.pop(section_key, None)
            continue
        candidate = section.get("api_key")
        if candidate is None:
            candidate = payload.get(top_key)
        if candidate is None and payload.get("provider") == section_key and "api_key" in payload:
            candidate = payload.get("api_key")
        if candidate is None:
            continue
        key_str = str(candidate).strip()
        if not key_str:
            continue
        if len(key_str) > 20_000:
            raise ValueError("API Key 长度异常，未保存")
        current_hint = mask_api_key(existing_secrets.get(section_key, ""))
        if current_hint and key_str == current_hint:
            continue
        updated[section_key] = key_str

    return updated


def save_asr_settings(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("ASR 设置格式无效")
    current = get_asr_settings()
    normalized = normalize_asr_settings(raw, current=current)
    existing_secrets = get_asr_secrets()
    updated_secrets = _extract_secret_updates(raw, existing_secrets)

    s_path = settings_file_path()
    s_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(s_path, normalized)

    sec_path = secrets_file_path()
    if updated_secrets:
        sec_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            sec_path.parent.chmod(0o700)
        except OSError:
            pass
        atomic_json(sec_path, {k: {"api_key": v} for k, v in updated_secrets.items()})
        try:
            sec_path.chmod(0o600)
        except OSError:
            pass
    elif sec_path.exists():
        sec_path.unlink(missing_ok=True)

    return normalized


def public_settings_snapshot(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(settings if isinstance(settings, dict) else get_asr_settings())
    secrets = get_asr_secrets()
    openai_key = secrets.get("openai_api", "")
    custom_key = secrets.get("custom_api", "")

    cfg.setdefault("openai_api", {})
    cfg["openai_api"].pop("api_key", None)
    cfg["openai_api"]["has_api_key"] = bool(openai_key)
    cfg["openai_api"]["key_hint"] = mask_api_key(openai_key)

    cfg.setdefault("custom_api", {})
    cfg["custom_api"].pop("api_key", None)
    cfg["custom_api"]["has_api_key"] = bool(custom_key)
    cfg["custom_api"]["key_hint"] = mask_api_key(custom_key)

    provider = cfg.get("provider", "local")
    if provider == "custom_api":
        active_key = custom_key
    else:
        active_key = openai_key
    cfg["has_api_key"] = bool(active_key)
    cfg["key_hint"] = mask_api_key(active_key)
    return cfg


def active_model_label(settings: dict[str, Any] | None = None) -> str:
    cfg = settings if isinstance(settings, dict) else get_asr_settings()
    provider = cfg.get("provider", "local")
    if provider == "openai_api":
        return str(cfg.get("openai_api", {}).get("model") or "gpt-4o-mini-transcribe")
    if provider == "custom_api":
        custom_cfg = cfg.get("custom_api", {})
        return str(custom_cfg.get("model") or custom_cfg.get("endpoint") or "custom-asr")
    local_override = str(cfg.get("local_model_path") or "").strip()
    if local_override:
        return Path(local_override).name or local_override
    return str(backend_info()["model"])


def get_configured_local_model_path(settings: dict[str, Any] | None = None) -> Path | None:
    cfg = settings if isinstance(settings, dict) else get_asr_settings()
    raw = str(cfg.get("local_model_path") or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def encode_wav_bytes(audio_np: Any, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Convert a float32 [-1.0, 1.0] mono numpy array into 16-bit PCM WAV bytes."""
    arr = np.asarray(audio_np, dtype=np.float32).reshape(-1)
    if arr.size:
        clipped = np.clip(arr, -1.0, 1.0)
        pcm16 = (clipped * 32767.0).astype("<i2")
        raw_frames = pcm16.tobytes()
    else:
        raw_frames = b""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(raw_frames)
    return buf.getvalue()


async def transcribe_via_openai_api(
    audio_np: Any,
    language: str | None,
    context: str | None,
    settings: dict[str, Any],
    api_key: str | None,
    timeout_seconds: float = 120.0,
    transport: Any = None,
) -> tuple[str, str]:
    """Transcribe audio via an OpenAI-compatible /audio/transcriptions endpoint."""
    openai_cfg = settings.get("openai_api", settings) if isinstance(settings, dict) else {}
    base_url = _normalize_openai_base_url(
        str(openai_cfg.get("base_url") or DEFAULT_ASR_PROVIDER_SETTINGS["openai_api"]["base_url"])
    )
    url = f"{base_url}/audio/transcriptions"
    model = str(
        openai_cfg.get("model") or DEFAULT_ASR_PROVIDER_SETTINGS["openai_api"]["model"]
    ).strip()
    effective_timeout = float(
        timeout_seconds or openai_cfg.get("timeout_seconds") or 120.0
    )

    wav_bytes = encode_wav_bytes(audio_np, SAMPLE_RATE)
    data: dict[str, str] = {
        "model": model,
        "response_format": "json",
    }
    extra_fields = openai_cfg.get("extra_fields")
    if isinstance(extra_fields, dict):
        for k, v in extra_fields.items():
            if k and v is not None:
                data[str(k)] = str(v)
    lang_clean = str(language or "").strip()
    if lang_clean and lang_clean.lower() != "auto":
        data["language"] = lang_clean
    prompt_clean = str(context or "").strip()
    if prompt_clean:
        data["prompt"] = prompt_clean

    headers: dict[str, str] = {}
    clean_key = str(api_key or "").strip()
    if clean_key:
        headers["Authorization"] = f"Bearer {clean_key}"

    files = {"file": ("audio.wav", wav_bytes, "audio/wav")}
    try:
        async with httpx.AsyncClient(timeout=effective_timeout, transport=transport) as client:
            response = await client.post(url, headers=headers, data=data, files=files)
    except Exception as exc:
        raise RuntimeError(
            f"OpenAI 语音转写请求失败：{_redact_secret(str(exc), clean_key)}"
        ) from exc

    if response.status_code >= 400:
        detail = response.text.strip()
        try:
            err_json = response.json()
            if isinstance(err_json, dict):
                err_obj = err_json.get("error")
                if isinstance(err_obj, dict) and err_obj.get("message"):
                    detail = str(err_obj["message"])
                elif err_json.get("detail"):
                    detail = str(err_json["detail"])
                elif err_json.get("message"):
                    detail = str(err_json["message"])
        except Exception:
            pass
        detail = _redact_secret(detail[:300], clean_key)
        raise RuntimeError(f"OpenAI 语音转写接口返回错误 ({response.status_code})：{detail}")

    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type or response.text.lstrip().startswith("{"):
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError("OpenAI 语音转写接口返回了无效的 JSON") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("OpenAI 语音转写接口返回格式异常")
        text = str(payload.get("text") or "").strip()
        detected = str(payload.get("language") or lang_clean or "zh").strip()
        return text, detected

    return response.text.strip(), (lang_clean or "zh")


async def transcribe_via_custom_api(
    audio_np: Any,
    language: str | None,
    context: str | None,
    settings: dict[str, Any],
    api_key: str | None,
    timeout_seconds: float = 120.0,
    transport: Any = None,
) -> tuple[str, str]:
    """Transcribe audio via a custom HTTP webhook / plugin endpoint."""
    custom_cfg = settings.get("custom_api", settings) if isinstance(settings, dict) else {}
    endpoint = str(custom_cfg.get("endpoint") or "").strip()
    if not endpoint:
        raise RuntimeError("未配置自定义 ASR 接口地址（endpoint）")
    endpoint = _validate_http_url(endpoint, "自定义 ASR 接口地址")
    model = str(custom_cfg.get("model") or "").strip()
    auth_header = str(custom_cfg.get("auth_header") or "Authorization").strip()
    raw_prefix = custom_cfg.get("auth_prefix")
    auth_prefix = "Bearer " if raw_prefix is None else str(raw_prefix)
    effective_timeout = float(
        timeout_seconds or custom_cfg.get("timeout_seconds") or 120.0
    )

    headers: dict[str, str] = {}
    clean_key = str(api_key or "").strip()
    if clean_key and auth_header:
        headers[auth_header] = f"{auth_prefix}{clean_key}"

    wav_bytes = encode_wav_bytes(audio_np, SAMPLE_RATE)
    lang_clean = str(language or "").strip()
    data: dict[str, str] = {
        "model": model,
        "language": "" if lang_clean.lower() == "auto" else lang_clean,
        "context": str(context or "").strip(),
    }
    files = {"file": ("audio.wav", wav_bytes, "audio/wav")}
    try:
        async with httpx.AsyncClient(timeout=effective_timeout, transport=transport) as client:
            response = await client.post(endpoint, headers=headers, data=data, files=files)
    except Exception as exc:
        raise RuntimeError(
            f"自定义 ASR 接口请求失败：{_redact_secret(str(exc), clean_key)}"
        ) from exc

    if response.status_code >= 400:
        detail = _redact_secret(response.text.strip()[:300], clean_key)
        raise RuntimeError(f"自定义 ASR 接口返回错误 ({response.status_code})：{detail}")

    try:
        payload = response.json()
    except ValueError:
        return response.text.strip(), (lang_clean or "zh")

    if not isinstance(payload, dict):
        raise RuntimeError("自定义 ASR 接口返回格式异常，需返回 JSON 对象")
    text = str(payload.get("text") or "").strip()
    detected = str(payload.get("language") or lang_clean or "zh").strip()
    return text, detected


async def transcribe_online(
    audio_np: Any,
    language: str | None,
    context: str | None,
    settings: dict[str, Any] | None = None,
    timeout_seconds: float | None = None,
    transport: Any = None,
) -> tuple[str, str, dict[str, Any]]:
    """Dispatch online transcription according to configured provider."""
    cfg = settings if isinstance(settings, dict) else get_asr_settings()
    provider = cfg.get("provider", "local")
    secrets = get_asr_secrets()

    if provider == "openai_api":
        openai_cfg = cfg.get("openai_api", {})
        eff_timeout = float(timeout_seconds or openai_cfg.get("timeout_seconds") or 120.0)
        text, detected = await transcribe_via_openai_api(
            audio_np,
            language,
            context,
            cfg,
            secrets.get("openai_api", ""),
            timeout_seconds=eff_timeout,
            transport=transport,
        )
        model_name = str(openai_cfg.get("model") or "gpt-4o-mini-transcribe")
        return text, detected, {
            "provider": "openai_api",
            "model": model_name,
            "device": "云端语音转写 API",
        }

    if provider == "custom_api":
        custom_cfg = cfg.get("custom_api", {})
        eff_timeout = float(timeout_seconds or custom_cfg.get("timeout_seconds") or 120.0)
        text, detected = await transcribe_via_custom_api(
            audio_np,
            language,
            context,
            cfg,
            secrets.get("custom_api", ""),
            timeout_seconds=eff_timeout,
            transport=transport,
        )
        model_name = str(custom_cfg.get("model") or custom_cfg.get("endpoint") or "custom-asr")
        return text, detected, {
            "provider": "custom_api",
            "model": model_name,
            "device": "云端语音转写 API",
        }

    raise ValueError(f"当前语音转写模式不是在线接口：{provider}")


async def test_asr_provider(
    payload: dict[str, Any] | None = None,
    transport: Any = None,
    model_manager: Any = None,
) -> dict[str, Any]:
    """Verify the configured or candidate ASR provider with 0.5s silence or local path check."""
    current = get_asr_settings()
    candidate = normalize_asr_settings(payload or {}, current=current) if payload else current
    secrets = _extract_secret_updates(payload or {}, get_asr_secrets()) if payload else get_asr_secrets()
    provider = candidate["provider"]

    if provider == "local":
        custom_raw = str(candidate.get("local_model_path") or "").strip()
        if custom_raw:
            target_path = Path(custom_raw).expanduser()
        elif model_manager is not None and getattr(model_manager, "model_path", None) is not None:
            target_path = Path(model_manager.model_path)
        else:
            target_path = default_model_path()
        exists = target_path.exists()
        ready = weights_ready(target_path) if exists else False
        return {
            "ok": bool(exists),
            "provider": "local",
            "model": target_path.name or backend_info()["model"],
            "model_path": str(target_path),
            "weights_ready": ready,
            "detail": (
                f"本机模型目录已就绪：{target_path}"
                if exists
                else f"本机模型目录不存在：{target_path}"
            ),
        }

    silence = np.zeros(int(SAMPLE_RATE * 0.5), dtype=np.float32)
    if provider == "openai_api":
        api_key = secrets.get("openai_api", "")
        text, lang = await transcribe_via_openai_api(
            silence,
            "zh",
            "",
            candidate,
            api_key,
            timeout_seconds=min(float(candidate["openai_api"].get("timeout_seconds", 30)), 30.0),
            transport=transport,
        )
        model_name = candidate["openai_api"]["model"]
        return {
            "ok": True,
            "provider": "openai_api",
            "model": model_name,
            "sample_text": text,
            "language": lang,
            "detail": f"OpenAI 兼容语音转写接口连接成功（{model_name}）",
        }

    if provider == "custom_api":
        api_key = secrets.get("custom_api", "")
        text, lang = await transcribe_via_custom_api(
            silence,
            "zh",
            "",
            candidate,
            api_key,
            timeout_seconds=min(float(candidate["custom_api"].get("timeout_seconds", 30)), 30.0),
            transport=transport,
        )
        model_name = candidate["custom_api"].get("model") or candidate["custom_api"]["endpoint"]
        return {
            "ok": True,
            "provider": "custom_api",
            "model": model_name,
            "sample_text": text,
            "language": lang,
            "detail": f"自定义语音转写接口连接成功（{model_name}）",
        }

    raise ValueError(f"不支持的语音转写引擎类型：{provider}")


def _build_settings_response(model_manager: Any = None) -> dict[str, Any]:
    public = public_settings_snapshot()
    default_local = (
        Path(model_manager.model_path)
        if model_manager is not None and getattr(model_manager, "model_path", None) is not None
        else default_model_path()
    )
    effective_local = (
        model_manager.effective_model_path
        if model_manager is not None and hasattr(model_manager, "effective_model_path")
        else (Path(public["local_model_path"]).expanduser() if public["local_model_path"] else default_local)
    )
    worker = getattr(model_manager, "worker", None) if model_manager is not None else None
    worker_alive = bool(worker is not None and worker.is_alive())
    runtime = {
        "status": getattr(model_manager, "status", "idle"),
        "detail": getattr(model_manager, "detail", ""),
        "device": (
            "云端语音转写 API"
            if public["provider"] in ("openai_api", "custom_api")
            else getattr(model_manager, "device", backend_info()["label"])
        ),
        "active_model": active_model_label(public),
        "local_worker_loaded": worker_alive,
    }
    return {
        **public,
        "settings": copy.deepcopy(public),
        "default_local_model_path": str(default_local),
        "effective_local_model_path": str(effective_local),
        "presets": copy.deepcopy(ASR_PRESETS),
        "runtime": runtime,
    }


def asr_settings_router(model_manager: Any = None) -> APIRouter:
    router = APIRouter(prefix="/api/asr/settings", tags=["asr-settings"])

    @router.get("")
    async def get_settings() -> dict[str, Any]:
        return _build_settings_response(model_manager)

    @router.put("")
    async def update_settings(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            saved = save_asr_settings(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if model_manager is not None:
            custom_raw = str(saved.get("local_model_path") or "").strip()
            new_custom_path = Path(custom_raw).expanduser() if custom_raw else None
            old_custom_path = getattr(model_manager, "custom_model_path", None)
            model_manager.custom_model_path = new_custom_path
            if saved["provider"] in ("openai_api", "custom_api"):
                label = active_model_label(saved)
                model_manager.status = "ready"
                model_manager.detail = f"在线语音转写已就绪 · {label}"
                if getattr(model_manager, "worker", None) is not None:
                    model_manager.schedule_unload(0.0)
            else:
                if old_custom_path != new_custom_path and getattr(model_manager, "worker", None) is not None:
                    await model_manager.release_if_idle()
                if getattr(model_manager, "worker", None) is None:
                    model_manager.status = "idle"
                    model_manager.detail = "Qwen3-ASR 已待命 · 点击转写时按需加载"

        response = _build_settings_response(model_manager)
        response["ok"] = True
        return response

    @router.post("/test")
    async def test_settings(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
        transport = getattr(model_manager, "_http_transport", None) if model_manager is not None else None
        try:
            return await test_asr_provider(payload, transport=transport, model_manager=model_manager)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return router
