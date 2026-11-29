"""Timestamps for server.log: uvicorn lines via logging config, app prints via a stdout wrapper."""
import copy
import sys
import time

STAMP = '%(asctime)s '
DATE_FORMAT = '%Y-%m-%d %H:%M:%S'


def stamp():
    return time.strftime(DATE_FORMAT)


def log_config():
    from uvicorn.config import LOGGING_CONFIG
    config = copy.deepcopy(LOGGING_CONFIG)
    for formatter in config['formatters'].values():
        formatter['fmt'] = STAMP + formatter['fmt']
        formatter['datefmt'] = DATE_FORMAT
        # Timestamps make ANSI colours pointless in a file.
        formatter['use_colors'] = False
    return config


class TimestampedStream:
    """Prefix each new line with a timestamp; everything else passes through."""
    def __init__(self, stream):
        self._stream, self._at_start = stream, True

    def write(self, text):
        if not text:
            return 0
        out = []
        for part in text.splitlines(True):
            if self._at_start and part.strip():
                out.append(stamp() + ' ')
            out.append(part)
            self._at_start = part.endswith('\n')
        self._stream.write(''.join(out))
        return len(text)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def install_print_timestamps():
    for name in ('stdout', 'stderr'):
        stream = getattr(sys, name)
        if not isinstance(stream, TimestampedStream):
            setattr(sys, name, TimestampedStream(stream))
