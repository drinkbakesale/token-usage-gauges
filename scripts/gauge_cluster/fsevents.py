"""What changed under a directory since last time, from the macOS FSEvents journal.

``read`` replays the system's own history from a saved cursor, so a session log
that was resumed is named without looking at every file, including changes made
while the collector was stopped. No sudo, no dependencies, no network. Anything
that could make the answer incomplete is reported as ``lost``.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time

REPLAY_TIMEOUT = 5.0
SETTLE = 0.2   # a write is in the journal about 10 ms after it happens

# FSEventStreamCreate flags: NoDefer, WatchRoot, FileEvents.
_CREATE_FLAGS = 0x02 | 0x04 | 0x10
# Event flags: MustScanSubDirs, user and kernel drops, ids wrapped, root changed.
_LOST = 0x01 | 0x02 | 0x04 | 0x08 | 0x20
_HISTORY_DONE = 0x10
_IS_DIR = 0x20000
_UTF8 = 0x08000100

_CALLBACK = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_char_p),
    ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint64))


def _libraries():
    core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    services = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    pointer, uint64 = ctypes.c_void_p, ctypes.c_uint64
    for library, name, result, arguments in (
            (core, "CFStringCreateWithCString", pointer, [pointer, ctypes.c_char_p, ctypes.c_uint32]),
            (core, "CFStringGetCString", ctypes.c_bool,
             [pointer, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]),
            (core, "CFArrayCreate", pointer, [pointer, pointer, ctypes.c_long, pointer]),
            (core, "CFUUIDCreateString", pointer, [pointer, pointer]),
            (core, "CFRelease", None, [pointer]),
            (services, "FSEventsGetCurrentEventId", uint64, []),
            (services, "FSEventsCopyUUIDForDevice", pointer, [ctypes.c_int32]),
            (services, "FSEventStreamCreate", pointer,
             [pointer, _CALLBACK, pointer, pointer, uint64, ctypes.c_double, ctypes.c_uint32]),
            (services, "FSEventStreamSetDispatchQueue", None, [pointer, pointer]),
            (services, "FSEventStreamStart", ctypes.c_bool, [pointer]),
            (services, "FSEventStreamFlushSync", None, [pointer]),
            (services, "FSEventStreamStop", None, [pointer]),
            (services, "FSEventStreamInvalidate", None, [pointer]),
            (services, "FSEventStreamRelease", None, [pointer]),
            (system, "dispatch_queue_create", pointer, [ctypes.c_char_p, pointer]),
            (system, "dispatch_release", None, [pointer])):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return core, services, system


class FSEventsJournal:
    """Cursor-based view of changes under ``root``."""

    def __init__(self, root):
        self.root = os.fspath(root)
        self._core, self._services, self._system = _libraries()

    def cursor(self):
        """Where history stands now, as ``[volume history id, event id]``, or None."""
        try:
            device = os.stat(self.root).st_dev
        except OSError:
            return None
        uuid = self._services.FSEventsCopyUUIDForDevice(device)
        if not uuid:
            return None  # this volume keeps no history
        text = self._core.CFUUIDCreateString(None, uuid)
        buffer = ctypes.create_string_buffer(64)
        ok = self._core.CFStringGetCString(text, buffer, len(buffer), _UTF8)
        self._core.CFRelease(text)
        self._core.CFRelease(uuid)
        if not ok:
            return None
        return [buffer.value.decode(), int(self._services.FSEventsGetCurrentEventId())]

    def read(self, since):
        """Changes after the ``since`` cursor: ``(changed, lost)``.

        ``changed`` maps a path relative to the root to True for a directory.
        ``lost`` means the history cannot vouch for every change.
        """
        now = self.cursor()
        if now is None or now[0] != since[0] or since[1] > now[1]:
            return {}, True
        time.sleep(SETTLE)
        base = os.path.realpath(self.root)
        changed, state, done = {}, {"lost": False}, threading.Event()

        def receive(_stream, _info, count, paths, flags, _ids):
            for index in range(count):
                if flags[index] & _HISTORY_DONE:
                    done.set()
                    continue
                if flags[index] & _LOST:
                    state["lost"] = True
                path = os.fsdecode(paths[index]).rstrip("/")
                if path.startswith(base + os.sep):
                    rel = path[len(base) + 1:]
                    changed[rel] = changed.get(rel, False) or bool(flags[index] & _IS_DIR)

        callback = _CALLBACK(receive)  # must outlive the stream
        core, services = self._core, self._services
        name = core.CFStringCreateWithCString(None, os.fsencode(base), _UTF8)
        items = (ctypes.c_void_p * 1)(name)
        array = core.CFArrayCreate(None, items, 1, None)
        stream = services.FSEventStreamCreate(None, callback, None, array, since[1], 0.0,
                                              _CREATE_FLAGS)
        queue = None
        try:
            if not stream:
                return {}, True
            queue = self._system.dispatch_queue_create(b"gauge-telemetry.fsevents", None)
            services.FSEventStreamSetDispatchQueue(stream, queue)
            try:
                if not services.FSEventStreamStart(stream):
                    return {}, True
                finished = done.wait(REPLAY_TIMEOUT)
                if finished:
                    services.FSEventStreamFlushSync(stream)  # what is still in flight
                services.FSEventStreamStop(stream)
            finally:
                services.FSEventStreamInvalidate(stream)
            return dict(changed), state["lost"] or not finished
        finally:
            if stream:
                services.FSEventStreamRelease(stream)
            if queue:
                self._system.dispatch_release(queue)
            core.CFRelease(array)
            core.CFRelease(name)


def open_journal(root):
    """A journal for ``root``, or None where FSEvents is not available."""
    if sys.platform != "darwin":
        return None
    try:
        return FSEventsJournal(root)
    except (OSError, AttributeError):
        return None
