"""Test only: let Linux run the macOS idle host (sonalore_app/standby.py).

Python imports this file at startup when tests/standby_acceptance.py puts this
folder on PYTHONPATH. It provides the few kqueue features the idle host uses
and enables standby in the full service. It never ships in a package.
"""
import os

if os.getenv('SONALORE_TEST_KQUEUE') == '1':
    import importlib.abc
    import importlib.util
    import select
    import selectors  # noqa: F401  asyncio must pick epoll before kqueue appears below
    import sys
    import time
    import types

    class Event:
        def __init__(self, ident, filter=-1, flags=1, fflags=0):
            self.ident = ident if isinstance(ident, int) else ident.fileno()
            self.filter, self.flags, self.fflags = filter, flags, fflags

    class Queue:
        def __init__(self):
            self.sockets, self.files = select.poll(), {}

        @staticmethod
        def stamp(descriptor):
            stat = os.fstat(descriptor)
            return stat.st_mtime_ns, stat.st_nlink, stat.st_size

        def control(self, changes, maximum, timeout=None):
            for change in changes or []:
                if change.filter == select.KQ_FILTER_READ:
                    os.fstat(change.ident)  # like kqueue, refuse a closed descriptor
                    self.sockets.register(change.ident, select.POLLIN)
                else:
                    self.files[change.ident] = self.stamp(change.ident)
            if not maximum:
                return []
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                found = []
                for descriptor, state in self.sockets.poll(20):
                    if state & select.POLLNVAL:  # closed descriptors leave a kqueue by themselves
                        self.sockets.unregister(descriptor)
                    else:
                        found.append(Event(descriptor, select.KQ_FILTER_READ))
                for descriptor, before in list(self.files.items()):
                    after = self.stamp(descriptor)
                    if after != before:
                        self.files[descriptor] = after
                        found.append(Event(descriptor, select.KQ_FILTER_VNODE))
                if found or deadline is not None and time.monotonic() >= deadline:
                    return found[:maximum]

        def close(self):
            pass

    for name, value in {'kqueue': Queue, 'kevent': Event, 'KQ_FILTER_READ': -1, 'KQ_FILTER_VNODE': -4,
                        'KQ_EV_ADD': 1, 'KQ_EV_CLEAR': 32, 'KQ_NOTE_DELETE': 1, 'KQ_NOTE_WRITE': 2,
                        'KQ_NOTE_RENAME': 32}.items():
        setattr(select, name, value)

    class DarwinSys(types.ModuleType):
        """`sys` for http_runtime alone, whose only platform check enables standby."""
        platform = 'darwin'

        def __getattr__(self, name):
            return getattr(sys, name)

    class EnableStandby(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            if name != 'sonalore_app.http_runtime':
                return None
            sys.meta_path.remove(self)
            spec = importlib.util.find_spec(name)
            execute = spec.loader.exec_module

            def exec_module(module):
                execute(module)
                module.sys = DarwinSys('sys')
            spec.loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, EnableStandby())
