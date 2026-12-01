"""Accept older installations' environment variables at process startup."""
import os


def adopt_legacy_environment(environ=None):
    if environ is None:
        environ = os.environ
    for name in tuple(environ):
        if name.startswith('QWEN_ASR_'):
            environ.setdefault('SONALORE_' + name.removeprefix('QWEN_ASR_'), environ[name])
    for setting in ('URL', 'ROOT'):
        old = 'QWENASR_' + setting
        if old in environ:
            environ.setdefault('SONALORE_' + setting, environ[old])
