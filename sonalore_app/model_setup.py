"""Shared launch/runtime model policy; downloads are an explicit operation."""
import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

from .paths import ROOT

# Local Qwen3-ASR runs on Apple Silicon through MLX, and on Windows/Linux
# through PyTorch on an NVIDIA GPU (CUDA). Both use the same 1.7B model.
BACKENDS = {
    'mlx': {'repo_id': 'mlx-community/Qwen3-ASR-1.7B-bf16', 'directory': 'models/Qwen3-ASR-1.7B-MLX-bf16',
            'model': 'Qwen3-ASR-1.7B-MLX-bf16', 'device': 'Apple Silicon MLX',
            'label': 'Apple Silicon GPU (MLX · BF16)'},
    'cuda': {'repo_id': 'Qwen/Qwen3-ASR-1.7B', 'directory': 'models/Qwen3-ASR-1.7B',
             'model': 'Qwen3-ASR-1.7B', 'device': 'NVIDIA CUDA',
             'label': 'NVIDIA GPU · CUDA (BF16)'},
}


def asr_backend():
    chosen = os.getenv('SONALORE_ASR_BACKEND') or ('mlx' if sys.platform == 'darwin' else 'cuda')
    if chosen not in BACKENDS:
        raise ValueError(f'SONALORE_ASR_BACKEND 只能是 {"、".join(BACKENDS)}')
    return chosen


def backend_info():
    return BACKENDS[asr_backend()]


def model_path():
    path = Path(os.getenv('SONALORE_MODEL_PATH', ROOT / backend_info()['directory'])).expanduser()
    return (path if path.is_absolute() else ROOT / path).resolve()


def weights_ready(path):
    if (path / 'model.safetensors').is_file():
        return True
    try:
        index = json.loads((path / 'model.safetensors.index.json').read_text(encoding='utf-8'))
        shards = set(index['weight_map'].values())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
    # An interrupted download can leave the index without every shard.
    return bool(shards) and all((path / shard).is_file() for shard in shards)


def launch_plan():
    path = model_path()
    return {'mode': 'local', 'path': path, 'local_required': True, 'ready': weights_ready(path)}


def requirements_path():
    # Linux uses the lock that every CI run installs. The macOS lock adds only
    # MLX helpers, which cannot transcribe there.
    return ROOT / {'win32': 'requirements-windows.lock', 'darwin': 'requirements.lock'}.get(
        sys.platform, 'requirements-core.lock')


def runtime_missing():
    """The Linux package has no PyTorch; 4.7 GB of weights alone could not transcribe."""
    return sys.platform == 'linux' and asr_backend() == 'cuda' and importlib.util.find_spec('torch') is None


def prepare_model(download=None, *, max_attempts=6):
    plan = launch_plan()
    if plan['ready']:
        return plan
    default_download = download is None
    if default_download:
        from huggingface_hub import snapshot_download
        download = snapshot_download
    last_error = None
    attempts = max(1, int(max_attempts)) if default_download else 4
    for attempt in range(1, attempts + 1):
        try:
            download(repo_id=backend_info()['repo_id'], local_dir=str(plan['path']), max_workers=2)
            plan = launch_plan()
            if plan['ready'] or not default_download:
                return plan
        except Exception as exc:
            last_error = exc
            plan = launch_plan()
            if plan['ready']:
                return plan
            if attempt >= attempts:
                raise
            if default_download:
                import time
                print(f'模型下载连接中断（{exc}），正在从断点自动续传（第 {attempt + 1}/{attempts} 次）…', flush=True)
                time.sleep(min(8.0, 1.5 * attempt))
    if last_error is not None:
        raise last_error
    return launch_plan()


def prepare_command():
    if os.getenv("SONALORE_PACKAGED") == "1":
        return "sonalore prepare 或打开解压目录中的 Prepare SonaLore"
    python = r'.venv\Scripts\python.exe' if sys.platform == 'win32' else '.venv/bin/python'
    return f"{python} -m sonalore_app.model_setup prepare"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['check', 'prepare', 'requirements'])
    args = parser.parse_args()
    if sys.platform == 'win32':
        # Without PYTHONUTF8 a redirected stdout uses the ANSI code page, which cannot print Chinese.
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(encoding='utf-8')
    if not os.getenv('SONALORE_DATA_DIR'):
        try:
            from dotenv import load_dotenv
        except ImportError:
            pass  # dependency selection also runs inside a fresh venv
        else:
            from .environment import adopt_legacy_environment
            load_dotenv(ROOT / '.env')
            adopt_legacy_environment()
    if args.action == 'requirements':
        print(requirements_path())
        return
    if runtime_missing():
        print('Linux 版不含本地转写运行库。请在「设置」中选择在线转写服务；'
              '有 NVIDIA 显卡时可自行安装 CUDA 版 PyTorch 和 transformers 后再准备模型。')
        sys.exit(args.action == 'prepare')
    plan = prepare_model() if args.action == 'prepare' else launch_plan()
    if plan['ready']:
        print(f"本地模型已准备：{plan['path']}；实际转写时加载。")
    else:
        print(f'网页服务可以启动；本地转写前请运行 {prepare_command()}。')


if __name__ == '__main__':
    main()
