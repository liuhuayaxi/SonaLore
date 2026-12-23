from tests import isolation  # noqa: F401

import os
import sys
import types
import unittest
from unittest.mock import patch

import numpy as np

from sonalore_app import model_runtime, model_setup


class BackendSelectionTests(unittest.TestCase):
    def test_platform_defaults_and_override(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SONALORE_ASR_BACKEND', None)
            with patch.object(model_setup.sys, 'platform', 'darwin'):
                self.assertEqual(model_setup.asr_backend(), 'mlx')
                self.assertTrue(str(model_setup.model_path()).endswith('Qwen3-ASR-1.7B-MLX-bf16'))
                self.assertEqual(model_setup.requirements_path().name, 'requirements.lock')
            with patch.object(model_setup.sys, 'platform', 'win32'):
                self.assertEqual(model_setup.asr_backend(), 'cuda')
                self.assertTrue(str(model_setup.model_path()).endswith('Qwen3-ASR-1.7B'))
                self.assertEqual(model_setup.requirements_path().name, 'requirements-windows.lock')
            with patch.object(model_setup.sys, 'platform', 'linux'):
                self.assertTrue(str(model_setup.model_path()).endswith('Qwen3-ASR-1.7B'))
                self.assertEqual(model_setup.requirements_path().name, 'requirements-core.lock')
        with patch.dict(os.environ, {'SONALORE_ASR_BACKEND': 'tpu'}):
            with self.assertRaises(ValueError):
                model_setup.asr_backend()

    def test_linux_without_pytorch_never_downloads_an_unusable_model(self):
        with (patch.object(model_setup.sys, 'platform', 'linux'),
              patch.object(model_setup.importlib.util, 'find_spec', return_value=None) as spec,
              patch.object(model_setup, 'prepare_model') as prepare, patch('builtins.print') as shown):
            for action, code in (('prepare', 1), ('check', 0)):
                with patch.object(model_setup.sys, 'argv', ['model_setup', action]), self.assertRaises(SystemExit) as stop:
                    model_setup.main()
                self.assertEqual(int(stop.exception.code), code)
                self.assertIn('在线转写', shown.call_args.args[0])
            prepare.assert_not_called()
            spec.return_value = object()
            self.assertFalse(model_setup.runtime_missing())

    def test_cuda_downloads_the_transformers_checkpoint(self):
        calls = []
        with patch.dict(os.environ, {'SONALORE_ASR_BACKEND': 'cuda', 'SONALORE_MODEL_PATH': '/nonexistent/asr'}):
            with self.assertRaises(OSError):
                model_setup.prepare_model(lambda **kw: (calls.append(kw), (_ for _ in ()).throw(OSError('offline'))))
        self.assertEqual(calls[0]['repo_id'], 'Qwen/Qwen3-ASR-1.7B')

    def test_sharded_weights_are_ready_only_when_every_shard_exists(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as raw:
            path = model_setup.Path(raw)
            (path / 'model.safetensors.index.json').write_text(json.dumps(
                {'weight_map': {'a': 'model-00001-of-00002.safetensors', 'b': 'model-00002-of-00002.safetensors'}}))
            (path / 'model-00001-of-00002.safetensors').write_bytes(b'x')
            self.assertFalse(model_setup.weights_ready(path))
            (path / 'model-00002-of-00002.safetensors').write_bytes(b'x')
            self.assertTrue(model_setup.weights_ready(path))

    def test_windows_lock_pins_cuda_runtime(self):
        lines = model_setup.ROOT.joinpath('requirements-windows.lock').read_text().splitlines()
        pins = dict(line.split('==', 1) for line in lines if '==' in line and not line.startswith('#'))
        self.assertTrue(pins['torch'].endswith('+cu128'))
        self.assertIn('qwen-asr', pins)
        self.assertNotIn('mlx-audio', pins)
        self.assertNotIn('uvloop', pins)


class CudaWorkerTests(unittest.TestCase):
    def fake_runtime(self, *, cuda=True, bf16=True):
        calls = {}
        torch = types.SimpleNamespace(bfloat16='bf16', float16='fp16')
        torch.cuda = types.SimpleNamespace(is_available=lambda: cuda, is_bf16_supported=lambda including_emulation=True: bf16 and not including_emulation,
                                           get_device_name=lambda index: 'NVIDIA GeForce RTX 4070')

        class Model:
            max_new_tokens = 512

            @classmethod
            def from_pretrained(cls, path, **kwargs):
                calls['load'] = (path, kwargs)
                return cls()

            def transcribe(self, audio, context, language):
                calls['transcribe'] = (audio, context, language, self.max_new_tokens)
                return [types.SimpleNamespace(text=' 你好 ', language='Chinese')]

        qwen = types.ModuleType('qwen_asr')
        qwen.Qwen3ASRModel = Model
        utils = types.ModuleType('qwen_asr.inference.utils')
        utils.SUPPORTED_LANGUAGES = ['Chinese', 'English']
        def normalize(value):
            s = str(value).strip()
            if not s:
                raise ValueError('language is empty')
            return s[:1].upper() + s[1:].lower()
        utils.normalize_language_name = normalize
        modules = {'torch': torch, 'qwen_asr': qwen, 'qwen_asr.inference': types.ModuleType('qwen_asr.inference'),
                   'qwen_asr.inference.utils': utils}
        return modules, calls

    def test_loads_on_gpu_and_maps_request_fields(self):
        modules, calls = self.fake_runtime()
        with patch.dict(sys.modules, modules):
            generate, device, _ = model_runtime._load_cuda('/models/asr')
            audio = np.zeros(16000, dtype=np.float32)
            text, language = generate(audio, 'chinese', '课程：信号与系统', {'max_tokens': 300})
        self.assertEqual(calls['load'][1]['device_map'], 'cuda:0')
        self.assertEqual(calls['load'][1]['dtype'], 'bf16')
        self.assertEqual(device, 'NVIDIA GeForce RTX 4070 · NVIDIA GPU · CUDA (BF16)')
        sent_audio, context, sent_language, budget = calls['transcribe']
        self.assertIs(sent_audio[0], audio)
        self.assertEqual(sent_audio[1], model_runtime.SAMPLE_RATE)
        self.assertEqual((context, sent_language, budget), ('课程：信号与系统', 'Chinese', 300))
        self.assertEqual((text, language), (' 你好 ', 'Chinese'))

    def test_unknown_language_is_auto_detected_and_old_gpus_use_fp16(self):
        modules, calls = self.fake_runtime(bf16=False)
        with patch.dict(sys.modules, modules):
            generate, device, precision = model_runtime._load_cuda('/models/asr')
            generate(np.zeros(10, dtype=np.float32), 'auto', None, {'max_tokens': 10})
        self.assertEqual(calls['load'][1]['dtype'], 'fp16')
        self.assertEqual(precision, 'FP16')
        manager = model_runtime.ModelManager(model_setup.Path('/models/asr'))
        self.assertEqual(manager.dtype, 'bfloat16')
        manager.precision = precision
        self.assertEqual(manager.dtype, 'float16')
        self.assertTrue(device.endswith('NVIDIA GPU · CUDA (FP16)'))
        self.assertEqual(calls['transcribe'][1:3], ('', None))
        with patch.dict(sys.modules, modules):
            generate(np.zeros(10, dtype=np.float32), '   ', None, {'max_tokens': 10})
        self.assertEqual(calls['transcribe'][1:3], ('', None))

    def test_cuda_transcribe_metrics_report_actual_gpu_and_windows_prepare_hint(self):
        import asyncio
        with patch.dict(os.environ, {'SONALORE_ASR_BACKEND': 'cuda'}):
            manager = model_runtime.ModelManager(model_setup.Path('/nonexistent/asr'))
        with patch.object(sys, 'platform', 'win32'), patch.dict(os.environ, SONALORE_PACKAGED='0'):
            asyncio.run(manager.load())
        self.assertRegex(manager.detail, r'\.venv\\Scripts\\python\.exe -m sonalore_app\.model_setup prepare')
        with patch.dict(os.environ, SONALORE_PACKAGED='1'):
            packaged = model_runtime.ModelManager(model_setup.Path('/nonexistent/asr'))
            asyncio.run(packaged.load())
        self.assertIn('sonalore prepare', packaged.detail)
        manager.device = 'Tesla T4 (CUDA · FP16)'
        manager.precision = 'FP16'
        metrics = {}
        async def fake_local(*_args, **_kwargs):
            return '你好', 'Chinese', 0.5
        with patch.object(manager, '_transcribe_local', side_effect=fake_local):
            asyncio.run(manager.transcribe(np.zeros(10, dtype=np.float32), None, '', metrics=metrics))
        self.assertEqual(metrics['device'], 'Tesla T4 (CUDA · FP16)')
        self.assertEqual(metrics['dtype'], 'float16')

    def test_missing_gpu_is_a_clear_load_error(self):
        modules, _ = self.fake_runtime(cuda=False)
        with patch.dict(sys.modules, modules), self.assertRaisesRegex(RuntimeError, 'NVIDIA'):
            model_runtime._load_cuda('/models/asr')


if __name__ == '__main__':
    unittest.main()
