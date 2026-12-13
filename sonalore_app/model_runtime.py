from __future__ import annotations

import asyncio
import multiprocessing as mp
import queue
import time
from collections import deque
from pathlib import Path
from typing import Any

from .lazy import lazy_module
from .async_tasks import await_owned_task

from .scheduler import PriorityGate
from .settings import SAMPLE_RATE, normalize_asr_params

np = lazy_module("numpy")


def _load_timeout(backend: str) -> int:
    # CUDA cold starts can exceed three minutes on memory-constrained Windows hosts.
    return 900 if backend == "cuda" else 180


def _load_mlx(model_path: str):
    from mlx_audio.stt import load

    model = load(model_path, lazy=False)

    def generate(audio, language, context, asr_params):
        generated = model.generate(audio, language=language, system_prompt=context or None, **asr_params)
        detected = generated.language
        if isinstance(detected, list):
            detected = detected[0] if detected else ""
        return generated.text, detected

    return generate, None, "BF16"


def _load_cuda(model_path: str):
    import torch
    from qwen_asr import Qwen3ASRModel
    from qwen_asr.inference.utils import SUPPORTED_LANGUAGES, normalize_language_name

    if not torch.cuda.is_available():
        raise RuntimeError("未检测到可用的 NVIDIA 显卡（CUDA）；请安装最新的 NVIDIA 驱动，或在设置中改用云端转写")
    # Turing and older GPUs have no fast BF16; FP16 keeps them on the GPU.
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported(including_emulation=False) else torch.float16
    model = Qwen3ASRModel.from_pretrained(model_path, dtype=dtype, device_map="cuda:0",
                                          max_inference_batch_size=1)
    precision = "BF16" if dtype == torch.bfloat16 else "FP16"
    device = f"{torch.cuda.get_device_name(0)} · NVIDIA GPU · CUDA ({precision})"

    def generate(audio, language, context, asr_params):
        # The Transformers backend decodes greedily; only the token budget applies.
        model.max_new_tokens = asr_params["max_tokens"]
        language = normalize_language_name(language) if language and str(language).strip() else None
        result = model.transcribe(audio=(audio, SAMPLE_RATE), context=context or "",
                                  language=language if language in SUPPORTED_LANGUAGES else None)[0]
        return result.text, result.language

    return generate, device, precision


def model_worker_main(model_path: str, requests: Any, results: Any, backend: str = "mlx") -> None:
    """Own the ASR runtime and all model memory in a disposable child process."""
    try:
        print(f"Qwen 子进程正在加载 {model_path}…", flush=True)
        from .local_compute import metal_lease
        with metal_lease(realtime=True, timeout=_load_timeout(backend)):
            generate, device, precision = (_load_cuda if backend == "cuda" else _load_mlx)(model_path)
        results.put({"type": "ready", "device": device, "precision": precision})
    except Exception as exc:
        results.put({"type": "load_error", "message": str(exc)})
        return

    while True:
        request = requests.get()
        if request.get("type") == "stop":
            return
        request_id = request.get("id")
        try:
            asr_params = normalize_asr_params(
                request.get("asr_params"), int(request.get("max_tokens", 384))
            )
            text, detected = generate(
                np.asarray(request["audio"], dtype=np.float32),
                request.get("language"),
                request.get("context"),
                asr_params,
            )
            results.put(
                {
                    "type": "result",
                    "id": request_id,
                    "text": text.strip(),
                    "language": str(detected or ""),
                }
            )
        except Exception as exc:
            results.put({"type": "infer_error", "id": request_id, "message": str(exc)})


class ModelManager:
    def __init__(self, model_path: Path) -> None:
        self.model_path = model_path
        self.custom_model_path: Path | None = None
        self._http_transport: Any = None
        self.worker: Any | None = None
        self.request_queue: Any | None = None
        self.result_queue: Any | None = None
        self.next_request_id = 1
        self.status = "idle"
        self.detail = "Qwen3-ASR 已待命 · 点击转写时按需加载"
        from .model_setup import asr_backend, backend_info
        self.backend = asr_backend()
        self.device = backend_info()["label"]
        self.precision = "BF16"
        self.load_seconds: float | None = None
        self.infer_lock = asyncio.Lock()
        self.scheduler = PriorityGate()
        self.measurements = deque(maxlen=500)
        self.last_realtime = 0.0
        self.load_lock = asyncio.Lock()
        self.connected_clients = 0
        self.active_jobs = 0
        self.unload_task: asyncio.Task[Any] | None = None
        self._unloading = False
        self._closing = False
        self._retained_unready_worker = False

    async def _worker_thread(self, operation: Any) -> None:
        """Keep the caller's locks until an uncancellable worker thread exits."""
        pending = asyncio.create_task(asyncio.to_thread(operation))
        await await_owned_task(pending)

    @property
    def effective_model_path(self) -> Path:
        custom = getattr(self, "custom_model_path", None)
        if custom is not None:
            return Path(custom).expanduser()
        from .asr_providers import get_configured_local_model_path
        configured = get_configured_local_model_path()
        if configured is not None:
            return configured
        return getattr(self, "model_path", Path("."))

    async def load(self, force_local: bool = False, inference_config=None) -> None:
        self.cancel_unload()
        if not force_local:
            from .asr_providers import active_model_label, get_asr_settings
            asr_cfg = get_asr_settings()
            if asr_cfg.get("provider") in ("openai_api", "custom_api"):
                model_label = active_model_label(asr_cfg)
                self.load_seconds = 0.0
                self.status = "ready"
                self.detail = f"在线语音转写已就绪 · {model_label}"
                return
        async with self.load_lock:
            if self.worker is not None and self.worker.is_alive():
                if getattr(self, '_retained_unready_worker', False):
                    raise RuntimeError("模型尚未加载成功且原子进程未退出，请先释放该进程后重试")
                self.schedule_unload()
                return
            target_model_path = self.effective_model_path
            self.status = "loading"
            self.detail = "正在按需加载 Qwen3-ASR-1.7B…"
            started = time.monotonic()
            load_completed = False
            def start_worker():
                nonlocal load_completed
                self._start_worker_sync()
                load_completed = True
                self._retained_unready_worker = False
            try:
                if not target_model_path.exists():
                    from .model_setup import prepare_command
                    raise FileNotFoundError(f"模型目录不存在：{target_model_path}；请运行 {prepare_command()}")
                await self._worker_thread(start_worker)
                self.load_seconds = round(time.monotonic() - started, 1)
                self.status = "ready"
                self.detail = f"Qwen3-ASR-1.7B {self.precision} 已就绪 · {self.device}"
                self.schedule_unload()
            except asyncio.CancelledError:
                # Loading may have completed after its requester disconnected.
                if load_completed and self.worker is not None and self.worker.is_alive():
                    self.status = "ready"
                    self.detail = f"Qwen3-ASR-1.7B {self.precision} 已就绪 · {self.device}"
                    self.load_seconds = round(time.monotonic() - started, 1)
                elif self.worker is not None and self.worker.is_alive():
                    self._retained_unready_worker = True
                    self.status = "error"
                    self.detail = "模型加载未完成，子进程尚未退出；暂不启动新模型"
                else:
                    self.status = "idle"
                    self.detail = "模型加载已取消 · 下次转写时自动加载"
                self.schedule_unload()
                raise
            except Exception as exc:  # pragma: no cover - exposed by health endpoint
                self._retained_unready_worker = bool(not load_completed and self.worker is not None and self.worker.is_alive())
                self.status = "error"
                self.detail = f"模型加载失败：{exc}"
                print(self.detail, flush=True)
                self.schedule_unload()

    def _start_worker_sync(self) -> None:
        self._stop_worker_sync()
        context = mp.get_context("spawn")
        self.request_queue = context.Queue(maxsize=2)
        self.result_queue = context.Queue(maxsize=2)
        self.worker = context.Process(
            target=model_worker_main,
            args=(str(self.effective_model_path), self.request_queue, self.result_queue, self.backend),
            daemon=True,
            name=f"sonalore-{self.backend}-worker",
        )
        self.worker.start()
        message = self._wait_for_worker_load()
        if message.get("type") != "ready":
            self._stop_worker_sync()
            raise RuntimeError(str(message.get("message") or "模型子进程加载失败"))
        if message.get("device"):
            self.device = message["device"]
        self.precision = message.get("precision") or self.precision

    def _wait_for_worker_load(self) -> dict[str, Any]:
        # One deadline covers process startup, waiting for the compute lease and loading weights.
        timeout = _load_timeout(self.backend)
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                return self.result_queue.get(timeout=min(5, remaining))
            except queue.Empty:
                if not self.worker.is_alive():
                    exitcode = self.worker.exitcode
                    self._stop_worker_sync()
                    raise RuntimeError(f"模型子进程在加载时退出（退出码 {exitcode}），请检查可用内存和显存") from None
        self._stop_worker_sync()
        raise RuntimeError(
            f"{self.backend.upper()} 模型子进程加载超时（{timeout} 秒，含等待计算资源的时间）。"
            "冷启动读取模型可能较慢，请检查磁盘速度、可用内存和显存后重试"
        )

    @property
    def dtype(self) -> str:
        return "float16" if self.precision == "FP16" else "bfloat16"

    def _stop_worker_sync(self) -> None:
        worker = self.worker
        request_queue = self.request_queue
        result_queue = self.result_queue
        if worker is not None and worker.is_alive():
            try:
                if request_queue is not None:
                    request_queue.put({"type": "stop"}, timeout=0.5)
            except Exception:
                pass
            worker.join(timeout=3)
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=3)
            if worker.is_alive():
                worker.kill()
                worker.join(timeout=3)
            if worker.is_alive():
                # Retain ownership: starting a new worker could duplicate GPU
                # allocations while the old process still uses these queues.
                raise RuntimeError("模型子进程未能退出，保留进程引用以防重复加载")
        for channel in (request_queue, result_queue):
            if channel is not None:
                try:
                    channel.close()
                    channel.cancel_join_thread()
                except Exception:
                    pass
        self._retained_unready_worker = False
        self.request_queue = None
        self.result_queue = None
        # Publish the lifecycle state before exposing a missing worker. The
        # event loop can observe these fields while this shutdown thread is
        # returning, before _unload_worker's async finally clause runs.
        if self._unloading or self.status == "ready":
            self.status = "idle"
            self.detail = "Qwen3-ASR 已卸载释放内存 · 下次转写时自动加载"
        self.worker = None

    def _infer_with_lease(
        self,
        audio: np.ndarray,
        language: str | None,
        context: str,
        max_tokens: int,
        asr_params: Any,
        timeout_seconds: float,
    ) -> tuple[str, str]:
        if (
            self.worker is None
            or not self.worker.is_alive()
            or self.request_queue is None
            or self.result_queue is None
        ):
            raise RuntimeError("模型子进程未运行")
        request_id = self.next_request_id
        self.next_request_id += 1
        self.request_queue.put(
            {
                "type": "transcribe",
                "id": request_id,
                "audio": np.asarray(audio, dtype=np.float32),
                "language": language,
                "context": context,
                "max_tokens": max_tokens,
                "asr_params": asr_params,
            }
        )
        try:
            message = self.result_queue.get(timeout=timeout_seconds)
        except queue.Empty as exc:
            self._stop_worker_sync()
            self.status = "idle"
            self.detail = "上一次转写超时，模型已释放；下次转写会自动重新加载"
            raise RuntimeError("模型子进程转写超时") from exc
        if message.get("id") != request_id:
            raise RuntimeError("模型子进程返回了错误的任务编号")
        if message.get("type") != "result":
            raise RuntimeError(str(message.get("message") or "模型转写失败"))
        return str(message.get("text") or ""), str(message.get("language") or "")

    def _infer_sync(self, audio, language, context, max_tokens, asr_params, timeout_seconds):
        from .local_compute import metal_lease
        with metal_lease(realtime=True, timeout=timeout_seconds):
            return self._infer_with_lease(audio, language, context, max_tokens, asr_params, timeout_seconds)

    def cancel_unload(self) -> None:
        # Only the idle timer/lock wait can be cancelled. Once shutdown starts,
        # a new request must wait for it, then load a fresh worker under the lock.
        if self._unloading:
            return
        if self.unload_task is not None and not self.unload_task.done():
            self.unload_task.cancel()
        self.unload_task = None

    def client_connected(self) -> None:
        self.connected_clients += 1
        self.schedule_unload()

    def client_disconnected(self) -> None:
        self.connected_clients = max(0, self.connected_clients - 1)
        self.schedule_unload()

    @property
    def idle_release_seconds(self) -> float:
        # A paused page is not a model lease. Keep a short warm interval for
        # live work, then let process exit return both RAM and Metal allocations.
        return 30.0 if self.connected_clients else 5.0

    def schedule_unload(self, delay: float | None = None) -> None:
        if self._closing or self._unloading or self.active_jobs or self.worker is None:
            return
        self.cancel_unload()
        self.unload_task = asyncio.create_task(self._unload_after(
            self.idle_release_seconds if delay is None else delay))

    async def _unload_after(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            if self.active_jobs:
                return
            async with self.infer_lock:
                async with self.load_lock:
                    if self.active_jobs or self.worker is None:
                        return
                    await self._unload_worker()
                    print("Qwen3-ASR 子进程已退出，模型内存已归还系统。", flush=True)
        except asyncio.CancelledError:
            pass
        finally:
            if self.unload_task is asyncio.current_task():
                self.unload_task = None

    async def _unload_worker(self) -> None:
        # Both worker locks must be held by the caller, including during cancel.
        self._unloading = True
        try:
            await self._worker_thread(self._stop_worker_sync)
        finally:
            self._unloading = False
            if self.worker is None:
                self.status = "idle"
                self.detail = "Qwen3-ASR 已卸载释放内存 · 下次转写时自动加载"
            else:
                self.status = "error"
                self.detail = "Qwen3-ASR 子进程尚未退出，暂不启动新模型"

    async def release_if_idle(self):
        async with self.infer_lock:
            async with self.load_lock:
                if not self.active_jobs and self.worker is not None:
                    await self._unload_worker()

    async def close(self) -> None:
        self._closing = True
        timer = self.unload_task
        self.cancel_unload()
        if timer is not None:
            await asyncio.gather(timer, return_exceptions=True)
        async with self.infer_lock:
            async with self.load_lock:
                await self._unload_worker()

    @property
    def realtime_pending(self):
        return time.monotonic() - self.last_realtime < 20 or bool(self.scheduler.snapshot()["realtime_queued"])

    def performance(self):
        result = {"scheduler": self.scheduler.snapshot(), "samples": len(self.measurements)}
        for kind in ("realtime", "background"):
            values = [m for m in self.measurements if m["kind"] == kind]
            result[kind] = {"count": len(values)}
            for field in ("queue_seconds", "load_seconds", "inference_seconds"):
                numbers = sorted(v[field] for v in values)
                result[kind][field] = {
                    "p50": round(float(np.percentile(numbers, 50)), 3) if numbers else None,
                    "p95": round(float(np.percentile(numbers, 95)), 3) if numbers else None,
                }
        return result

    async def transcribe(self, audio, language, context, max_tokens=384, asr_params=None,
                         timeout_seconds=180.0, priority=10, metrics=None, is_current=None, inference_config=None, operation_dir=None,
                         on_provider=None, transport=None):
        from .asr_providers import get_asr_settings, public_settings_snapshot
        from .inference_providers import local_settings
        asr_cfg = get_asr_settings()
        provider = asr_cfg.get("provider", "local")
        if provider in ("openai_api", "custom_api"):
            if on_provider is not None:
                on_provider({'provider': provider, 'state': 'running', 'fallback': False})
            try:
                return await self._transcribe_online(
                    audio, language, context, timeout_seconds=timeout_seconds,
                    priority=priority, metrics=metrics, is_current=is_current,
                    asr_cfg=asr_cfg, transport=transport,
                )
            except Exception as exc:
                if not asr_cfg.get("fallback_to_local"):
                    raise
                if on_provider is not None:
                    on_provider({'provider': 'local', 'state': 'running', 'fallback': True})
                result = await self._transcribe_local(
                    audio, language, context, max_tokens, asr_params, timeout_seconds, priority, metrics, is_current,
                )
                if metrics is not None:
                    from .model_setup import BACKENDS
                    backend = getattr(self, "backend", "mlx")
                    info = BACKENDS[backend]
                    eff_path = self.effective_model_path
                    base_path = getattr(self, "model_path", eff_path)
                    model_name = eff_path.name if eff_path != base_path else info['model']
                    metrics.update(
                        provider='local',
                        fallback=True,
                        primary_provider=provider,
                        fallback_error=str(exc),
                        config_snapshot=public_settings_snapshot(asr_cfg),
                        model=model_name,
                        dtype=self.dtype,
                        device=getattr(self, "device", info['device']) if backend == 'cuda' else info['device'],
                        gpu_verification='unknown',
                    )
                return result

        if on_provider is not None:
            on_provider({'provider': 'local', 'state': 'running', 'fallback': False})
        result = await self._transcribe_local(
            audio, language, context, max_tokens, asr_params, timeout_seconds, priority, metrics, is_current,
        )
        if metrics is not None:
            from .model_setup import BACKENDS
            backend = getattr(self, "backend", "mlx")
            info = BACKENDS[backend]
            eff_path = self.effective_model_path
            base_path = getattr(self, "model_path", eff_path)
            model_name = eff_path.name if eff_path != base_path else info['model']
            metrics.update(provider='local', fallback=False, config_snapshot=local_settings(),
                model=model_name, dtype=self.dtype,
                device=getattr(self, "device", info['device']) if backend == 'cuda' else info['device'],
                gpu_verification='unknown')
        return result

    async def _transcribe_online(
        self,
        audio: np.ndarray,
        language: str | None,
        context: str,
        timeout_seconds: float = 180.0,
        priority: int = 10,
        metrics: dict | None = None,
        is_current: Any = None,
        asr_cfg: dict | None = None,
        transport: Any = None,
    ) -> tuple[str, str, float]:
        from .asr_providers import get_asr_settings, public_settings_snapshot, transcribe_online
        cfg = asr_cfg if isinstance(asr_cfg, dict) else get_asr_settings()
        provider = cfg.get("provider", "openai_api")
        self.active_jobs = getattr(self, "active_jobs", 0) + 1
        if hasattr(self, "cancel_unload"):
            self.cancel_unload()
        try:
            audio_np = np.asarray(audio, dtype=np.float32)
            duration_seconds = len(audio_np) / SAMPLE_RATE
            started = time.monotonic()
            if priority < 10:
                self.last_realtime = time.monotonic()
            scheduler = getattr(self, "scheduler", None)
            if scheduler is None:
                scheduler = PriorityGate()
                self.scheduler = scheduler
            async with scheduler.slot(priority):
                acquired = time.monotonic()
                if is_current is not None and not is_current():
                    return "", "", 0.0
                infer_started = time.monotonic()
                eff_transport = transport if transport is not None else getattr(self, "_http_transport", None)
                text, detected, online_meta = await transcribe_online(
                    audio_np,
                    language,
                    context,
                    settings=cfg,
                    timeout_seconds=timeout_seconds,
                    transport=eff_transport,
                )
                measured = {
                    "kind": "realtime" if priority < 10 else "background",
                    "audio_seconds": round(duration_seconds, 3),
                    "queue_seconds": round(acquired - started, 3),
                    "load_seconds": 0.0,
                    "inference_seconds": round(time.monotonic() - infer_started, 3),
                }
                if hasattr(self, "measurements") and self.measurements is not None:
                    self.measurements.append(measured)
                if metrics is not None:
                    metrics.update(measured)
                    metrics.update(
                        provider=provider,
                        fallback=False,
                        config_snapshot=public_settings_snapshot(cfg),
                        model=online_meta["model"],
                        dtype="api",
                        device=online_meta.get("device", "云端语音转写 API"),
                        gpu_verification="cloud_api",
                    )
                self.status = "ready"
                self.detail = f"在线语音转写已就绪 · {online_meta['model']}"
            return text, detected, round(time.monotonic() - started, 2)
        finally:
            self.active_jobs = max(0, getattr(self, "active_jobs", 1) - 1)
            if hasattr(self, "schedule_unload"):
                self.schedule_unload()

    async def _transcribe_local(
        self,
        audio: np.ndarray,
        language: str | None,
        context: str,
        max_tokens: int = 384,
        asr_params: Any = None,
        timeout_seconds: float = 180.0,
        priority: int = 10,
        metrics: dict | None = None,
        is_current: Any = None,
    ) -> tuple[str, str, float]:
        self.active_jobs += 1
        self.cancel_unload()
        try:
            validated_asr_params = normalize_asr_params(asr_params, max_tokens)
            duration_seconds = len(audio) / SAMPLE_RATE
            # A course-level max_tokens value is a safety ceiling. Scaling the
            # effective limit to clip length prevents noisy/silent audio from
            # decoding thousands of hallucinated tokens before it can stop.
            dynamic_token_limit = min(1_536, max(192, int(duration_seconds * 10) + 128))
            validated_asr_params["max_tokens"] = min(
                int(validated_asr_params["max_tokens"]), dynamic_token_limit
            )
            started = time.monotonic()
            audio_np = np.asarray(audio, dtype=np.float32)
            if priority < 10:
                self.last_realtime = time.monotonic()
            async with self.scheduler.slot(priority):
                acquired = time.monotonic()
                if is_current is not None and not is_current():
                    return "", "", 0.0
                async def infer():
                    async with self.infer_lock:
                        await self.load(force_local=True)
                        loaded = time.monotonic()
                        if self.status != "ready" or self.worker is None or not self.worker.is_alive():
                            raise RuntimeError(self.detail)
                        result = await asyncio.to_thread(
                            self._infer_sync, audio_np, language, context, max_tokens,
                            validated_asr_params, max(30.0, min(float(timeout_seconds), 600.0)),
                        )
                        measured = {"kind": "realtime" if priority < 10 else "background",
                                    "audio_seconds": round(duration_seconds, 3),
                                    "queue_seconds": round(acquired - started, 3),
                                    "load_seconds": round(loaded - acquired, 3),
                                    "inference_seconds": round(time.monotonic() - loaded, 3)}
                        self.measurements.append(measured)
                        if metrics is not None:
                            metrics.update(measured)
                        return result
                # Cancellation must not release the GPU while its thread still owns it.
                inference = asyncio.create_task(infer())
                text, detected = await await_owned_task(inference)
            return text, detected, round(time.monotonic() - started, 2)
        finally:
            self.active_jobs = max(0, self.active_jobs - 1)
            self.schedule_unload()
