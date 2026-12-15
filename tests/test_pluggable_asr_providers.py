"""Tests for pluggable ASR providers (local override, OpenAI-compatible API, custom webhook)."""
from tests import isolation  # noqa: F401

import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
import numpy as np

from sonalore_app import asr_providers, paths
from sonalore_app.model_runtime import ModelManager


def _parse_multipart_parts(content: bytes, content_type: str) -> dict[str, tuple[str | None, bytes]]:
    """Minimal parser for multipart/form-data request bodies in tests."""
    boundary = ""
    for item in content_type.split(";"):
        item = item.strip()
        if item.startswith("boundary="):
            boundary = item.split("=", 1)[1].strip('"')
            break
    if not boundary:
        raise AssertionError(f"Missing boundary in Content-Type: {content_type}")
    delimiter = f"--{boundary}".encode()
    parts: dict[str, tuple[str | None, bytes]] = {}
    for chunk in content.split(delimiter):
        chunk = chunk.strip(b"\r\n")
        if not chunk or chunk == b"--":
            continue
        header_blob, sep, body = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        if body.endswith(b"\r\n--"):
            body = body[:-4]
        header_text = header_blob.decode("utf-8", errors="replace")
        field_name = None
        filename = None
        for token in header_text.split(";"):
            token = token.strip()
            if token.startswith('name="'):
                field_name = token[6:].split('"', 1)[0]
            elif token.startswith('filename="'):
                filename = token[10:].split('"', 1)[0]
        if field_name:
            parts[field_name] = (filename, body)
    return parts


class PluggableAsrProvidersTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.private_dir = Path(self._tmp.name) / "private"
        self.private_dir.mkdir(parents=True, exist_ok=True)
        self._patcher = patch.object(paths, "PRIVATE_ROOT", self.private_dir)
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def test_encode_wav_bytes_produces_16khz_16bit_mono_pcm(self):
        t = np.linspace(0.0, 0.25, 4000, endpoint=False, dtype=np.float32)
        sine = 0.5 * np.sin(2.0 * np.pi * 440.0 * t)
        wav_bytes = asr_providers.encode_wav_bytes(sine, sample_rate=16000)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav_bytes[:16])
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), 4000)

    async def test_settings_endpoints_and_secret_masking(self):
        import app

        raw_secret = "sk-live-secret-token-9876543210"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app),
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765"},
        ) as client:
            initial = await client.get("/api/asr/settings")
            self.assertEqual(initial.status_code, 200)
            init_data = initial.json()
            self.assertEqual(init_data["provider"], "local")
            self.assertFalse(init_data["has_api_key"])
            self.assertEqual(init_data["key_hint"], "")
            self.assertTrue(len(init_data["presets"]) >= 4)

            put_resp = await client.put(
                "/api/asr/settings",
                json={
                    "provider": "openai_api",
                    "fallback_to_local": True,
                    "openai_api": {
                        "base_url": "https://api.siliconflow.cn/v1/",
                        "model": "FunAudioLLM/SenseVoiceSmall",
                        "timeout_seconds": 90,
                        "api_key": raw_secret,
                    },
                },
            )
            self.assertEqual(put_resp.status_code, 200)
            put_data = put_resp.json()
            self.assertTrue(put_data["ok"])
            self.assertEqual(put_data["provider"], "openai_api")
            self.assertTrue(put_data["fallback_to_local"])
            self.assertEqual(put_data["openai_api"]["base_url"], "https://api.siliconflow.cn/v1")
            self.assertEqual(put_data["openai_api"]["model"], "FunAudioLLM/SenseVoiceSmall")
            self.assertTrue(put_data["has_api_key"])
            self.assertEqual(put_data["key_hint"], "sk-...3210")
            self.assertNotIn(raw_secret, json.dumps(put_data))

            get_resp = await client.get("/api/asr/settings")
            self.assertEqual(get_resp.status_code, 200)
            get_data = get_resp.json()
            self.assertEqual(get_data["provider"], "openai_api")
            self.assertTrue(get_data["openai_api"]["has_api_key"])
            self.assertEqual(get_data["openai_api"]["key_hint"], "sk-...3210")
            self.assertNotIn("api_key", get_data["openai_api"])
            self.assertNotIn(raw_secret, json.dumps(get_data))

            settings_disk = json.loads((self.private_dir / "asr-settings.json").read_text(encoding="utf-8"))
            self.assertNotIn(raw_secret, json.dumps(settings_disk))
            secrets_disk = json.loads((self.private_dir / "asr-secrets.json").read_text(encoding="utf-8"))
            self.assertEqual(secrets_disk["openai_api"]["api_key"], raw_secret)

    async def test_openai_api_transcription_via_model_manager(self):
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization")
            captured["content_type"] = request.headers.get("Content-Type", "")
            captured["parts"] = _parse_multipart_parts(request.content, captured["content_type"])
            return httpx.Response(
                200,
                json={"text": "  光电探测器响应度与量子效率的关系  ", "language": "zh"},
            )

        transport = httpx.MockTransport(handler)
        asr_providers.save_asr_settings(
            {
                "provider": "openai_api",
                "openai_api": {
                    "base_url": "https://api.openai.com/v1",
                    "model": "gpt-4o-mini-transcribe",
                    "timeout_seconds": 60,
                    "api_key": "sk-test-openai-key-1234",
                },
            }
        )

        manager = ModelManager(Path("/nonexistent/local/model"))
        await manager.load()
        self.assertEqual(manager.status, "ready")
        self.assertIn("gpt-4o-mini-transcribe", manager.detail)
        self.assertIsNone(manager.worker)

        events = []
        metrics: dict = {}
        audio = np.zeros(8000, dtype=np.float32)
        text, lang, elapsed = await manager.transcribe(
            audio,
            "zh",
            "课程：光电子器件；术语：响应度、量子效率",
            metrics=metrics,
            on_provider=events.append,
            transport=transport,
        )

        self.assertEqual(text, "光电探测器响应度与量子效率的关系")
        self.assertEqual(lang, "zh")
        self.assertGreaterEqual(elapsed, 0.0)
        self.assertEqual(events, [{"provider": "openai_api", "state": "running", "fallback": False}])
        self.assertEqual(captured["url"], "https://api.openai.com/v1/audio/transcriptions")
        self.assertEqual(captured["auth"], "Bearer sk-test-openai-key-1234")

        parts = captured["parts"]
        self.assertEqual(parts["model"][1].decode(), "gpt-4o-mini-transcribe")
        self.assertEqual(parts["language"][1].decode(), "zh")
        self.assertEqual(parts["prompt"][1].decode(), "课程：光电子器件；术语：响应度、量子效率")
        filename, wav_payload = parts["file"]
        self.assertEqual(filename, "audio.wav")
        self.assertTrue(wav_payload.startswith(b"RIFF"))
        with wave.open(io.BytesIO(wav_payload), "rb") as wf:
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), 8000)

        self.assertEqual(metrics["provider"], "openai_api")
        self.assertFalse(metrics["fallback"])
        self.assertEqual(metrics["model"], "gpt-4o-mini-transcribe")
        self.assertEqual(metrics["device"], "云端语音转写 API")
        self.assertEqual(metrics["load_seconds"], 0.0)
        self.assertEqual(metrics["audio_seconds"], 0.5)
        self.assertEqual(len(manager.measurements), 1)

    async def test_custom_api_transcription_and_fallback_to_local(self):
        captured: dict = {}

        def custom_handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["header"] = request.headers.get("X-ASR-Token")
            captured["parts"] = _parse_multipart_parts(
                request.content, request.headers.get("Content-Type", "")
            )
            return httpx.Response(200, json={"text": "自定义插件识别文本", "language": "Chinese"})

        asr_providers.save_asr_settings(
            {
                "provider": "custom_api",
                "custom_api": {
                    "endpoint": "http://127.0.0.1:9000/v1/asr",
                    "model": "sensevoice-plugin",
                    "auth_header": "X-ASR-Token",
                    "auth_prefix": "Token ",
                    "api_key": "custom-secret-xyz987",
                },
            }
        )

        manager = ModelManager(Path("/nonexistent/local/model"))
        metrics: dict = {}
        text, lang, _ = await manager.transcribe(
            np.zeros(4000, dtype=np.float32),
            "zh",
            "微机原理",
            metrics=metrics,
            transport=httpx.MockTransport(custom_handler),
        )
        self.assertEqual(text, "自定义插件识别文本")
        self.assertEqual(lang, "Chinese")
        self.assertEqual(captured["url"], "http://127.0.0.1:9000/v1/asr")
        self.assertEqual(captured["header"], "Token custom-secret-xyz987")
        self.assertEqual(captured["parts"]["model"][1].decode(), "sensevoice-plugin")
        self.assertEqual(captured["parts"]["context"][1].decode(), "微机原理")
        self.assertEqual(metrics["provider"], "custom_api")
        self.assertEqual(metrics["model"], "sensevoice-plugin")

        # Now test fallback_to_local when online API returns 503
        def failing_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="upstream overloaded custom-secret-xyz987")

        asr_providers.save_asr_settings({"provider": "custom_api", "fallback_to_local": False})
        with self.assertRaises(RuntimeError) as ctx:
            await manager.transcribe(
                np.zeros(1600, dtype=np.float32),
                "zh",
                "",
                transport=httpx.MockTransport(failing_handler),
            )
        self.assertNotIn("custom-secret-xyz987", str(ctx.exception))

        asr_providers.save_asr_settings({"provider": "custom_api", "fallback_to_local": True})
        manager = ModelManager(Path(self._tmp.name))
        worker = Mock()
        worker.is_alive.return_value = True
        manager._start_worker_sync = Mock(side_effect=lambda: setattr(manager, "worker", worker))
        manager._infer_sync = Mock(return_value=("本机回退转写结果", "Chinese"))
        self.addCleanup(manager.cancel_unload)
        events = []
        fallback_metrics: dict = {}
        text, lang, _ = await manager.transcribe(
            np.zeros(1600, dtype=np.float32),
            "zh",
            "",
            metrics=fallback_metrics,
            on_provider=events.append,
            transport=httpx.MockTransport(failing_handler),
        )
        self.assertEqual(text, "本机回退转写结果")
        manager._start_worker_sync.assert_called_once()
        manager._infer_sync.assert_called_once()
        self.assertTrue(fallback_metrics["fallback"])
        self.assertEqual(fallback_metrics["provider"], "local")
        self.assertEqual(fallback_metrics["primary_provider"], "custom_api")
        self.assertEqual(
            events,
            [
                {"provider": "custom_api", "state": "running", "fallback": False},
                {"provider": "local", "state": "running", "fallback": True},
            ],
        )

        # Verify real _transcribe_local -> load(force_local=True) starts the local worker
        # even while provider is still configured as custom_api.
        fake_model_dir = Path(self._tmp.name) / "fake-local-asr"
        fake_model_dir.mkdir(parents=True, exist_ok=True)
        real_manager = ModelManager(fake_model_dir)
        real_manager.custom_model_path = fake_model_dir
        starts = []

        class _AliveWorker:
            def is_alive(self):
                return True

        def fake_start():
            starts.append(1)
            real_manager.worker = _AliveWorker()

        real_manager._start_worker_sync = fake_start
        real_manager._infer_sync = lambda *_args, **_kwargs: ("真实回退加载成功", "Chinese")
        real_manager.schedule_unload = lambda: None
        text2, lang2, _ = await real_manager.transcribe(
            np.zeros(1600, dtype=np.float32),
            "zh",
            "",
            transport=httpx.MockTransport(failing_handler),
        )
        self.assertEqual(len(starts), 1)
        self.assertEqual(text2, "真实回退加载成功")
        self.assertEqual(lang2, "Chinese")

    async def test_switch_back_to_local_and_custom_local_model_path_override(self):
        import app

        custom_dir = Path(self._tmp.name) / "my-custom-qwen3-asr"
        custom_dir.mkdir(parents=True, exist_ok=True)
        (custom_dir / "model.safetensors").write_bytes(b"weights")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app),
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765"},
        ) as client:
            put_resp = await client.put(
                "/api/asr/settings",
                json={
                    "provider": "local",
                    "local_model_path": str(custom_dir),
                },
            )
            self.assertEqual(put_resp.status_code, 200)
            put_data = put_resp.json()
            self.assertEqual(put_data["provider"], "local")
            self.assertEqual(put_data["effective_local_model_path"], str(custom_dir))
            self.assertEqual(app.model_manager.effective_model_path, custom_dir)

            test_resp = await client.post("/api/asr/settings/test", json={})
            self.assertEqual(test_resp.status_code, 200)
            test_data = test_resp.json()
            self.assertTrue(test_data["ok"])
            self.assertEqual(test_data["provider"], "local")
            self.assertTrue(test_data["weights_ready"])
            self.assertEqual(test_data["model_path"], str(custom_dir))

        manager = ModelManager(Path("/default/model/path"))
        self.assertEqual(manager.effective_model_path, custom_dir)
        manager._transcribe_local = AsyncMock(return_value=("本机自定义模型结果", "Chinese", 0.2))
        metrics: dict = {}
        text, _, _ = await manager.transcribe(
            np.zeros(1600, dtype=np.float32), "zh", "", metrics=metrics
        )
        self.assertEqual(text, "本机自定义模型结果")
        self.assertEqual(metrics["provider"], "local")
        self.assertEqual(metrics["model"], "my-custom-qwen3-asr")

        # Reset custom_model_path back to empty
        asr_providers.save_asr_settings({"provider": "local", "local_model_path": ""})
        app.model_manager.custom_model_path = None
        self.assertEqual(manager.effective_model_path, Path("/default/model/path"))


if __name__ == "__main__":
    unittest.main()
