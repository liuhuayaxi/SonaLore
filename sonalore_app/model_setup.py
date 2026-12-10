"""Shared launch/runtime model policy; downloads are an explicit operation."""
import argparse
import os
import sys
from pathlib import Path

from .paths import ROOT


def model_path():
    path = Path(os.getenv('SONALORE_MODEL_PATH', ROOT / 'models/Qwen3-ASR-1.7B-MLX-bf16')).expanduser()
    return (path if path.is_absolute() else ROOT / path).resolve()


def launch_plan():
    path = model_path()
    return {'mode': 'local', 'path': path, 'local_required': True,
            'ready': (path / 'model.safetensors').is_file() or
                     (path / 'model.safetensors.index.json').is_file()}


def requirements_path():
    return ROOT / 'requirements.lock'


def prepare_model(download=None):
    plan = launch_plan()
    if plan['ready']:
        return plan
    if download is None:
        from huggingface_hub import snapshot_download
        download = snapshot_download
    download(repo_id='mlx-community/Qwen3-ASR-1.7B-bf16', local_dir=str(plan['path']), max_workers=2)
    return launch_plan()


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
    plan = prepare_model() if args.action == 'prepare' else launch_plan()
    if plan['ready']:
        print(f"本地模型已准备：{plan['path']}；实际转写时加载。")
    else:
        print('网页服务可以启动；本地转写前请运行 .venv/bin/python -m sonalore_app.model_setup prepare。')


if __name__ == '__main__':
    main()
