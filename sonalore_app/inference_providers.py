"""Local recognition routing, including normalization of saved task snapshots."""
import hashlib
import json

from .paths import ROOT

DEFAULTS = {'mineru_provider': 'local', 'asr_provider': 'local', 'knowledge_provider': 'local'}
LEGACY_TOKEN_REFERENCE = 'remote-infer/token'


def local_settings():
    return dict(DEFAULTS)


class InferenceSettings:
    def read(self):
        return local_settings()

    def for_task(self, _kind, _snapshot=None):
        # Older recordings can still contain remote routing fields. A task
        # reads its saved source and progress but always computes locally.
        return local_settings()

    for_new_task = for_task


inference_settings = InferenceSettings()


def parse_document(source, output, local_runner, progress=None, stop=None, config=None, receipt_path=None):
    from .conversion_control import check_stopped
    check_stopped(stop)
    value = local_runner()
    return {'provider': 'local', 'fallback': False, **(value if isinstance(value, dict) else {})}


def runtime_fingerprint(config):
    """Identify the local MinerU runtime and PDF builder for artifact reuse."""
    from .pdf_ai import find_mineru_binary, runtime_info
    binary = find_mineru_binary()
    if binary is None:
        return None
    info = runtime_info(binary)
    builder = ROOT / 'scripts/build_ai_friendly_pdf.py'
    return hashlib.sha256(json.dumps({'runtime': info,
        'binary': hashlib.sha256(binary.read_bytes()).hexdigest(),
        'builder': hashlib.sha256(builder.read_bytes()).hexdigest()}, sort_keys=True).encode()).hexdigest()
