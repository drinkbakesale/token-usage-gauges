"""List a directory a block at a time, resumable by a later process (macOS).

``os.scandir`` cannot be resumed, so finishing a large directory across ticks
needs the kernel's directory position. That position is only exact while the
kernel still caches the listing; after a few idle minutes or a remount it is a
plain index, and entries deleted before it make it point too far ahead. Names
keep their order, so a resume re-reads the previous block and requires a name
already seen. Until one is found it steps further back, at worst to the start.

A listing is a JSON-able dict: ``marks`` holds, per block read, the position
after it and its last few names.
"""

from __future__ import annotations

import ctypes
import os
import struct

MAX_BLOCK = 4096
# Smallest record the kernel returns is at least this; a block of N * 24 bytes
# therefore holds at most N entries.
MIN_RECORD = 24
MIN_BUDGET = 22            # 528 bytes, enough for one 255-character name
ANCHORS = 8
RESUME_BLOCKS = 3          # tolerates names added before the position
_HEADER = struct.Struct("<QQHHB")  # inode, seek, record length, name length, type


def new_listing() -> dict:
    return {"marks": [], "back": 1}


def read_block(fd, position, size):
    """(names including "." and "..", position after them); no names at the end."""
    try:
        read = ctypes.CDLL(None, use_errno=True).__getattr__("__getdirentries64")
    except AttributeError:
        raise OSError("this system cannot resume a directory listing") from None
    read.restype = ctypes.c_ssize_t
    read.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t,
                     ctypes.POINTER(ctypes.c_long)]
    buffer = ctypes.create_string_buffer(size)
    os.lseek(fd, position, os.SEEK_SET)
    length = read(fd, buffer, size, ctypes.byref(ctypes.c_long()))
    if length < 0:
        raise OSError(ctypes.get_errno(), "directory listing failed")
    names, offset, raw = [], 0, buffer.raw
    while offset < length:
        inode, _seek, record, name_length, _type = _HEADER.unpack_from(raw, offset)
        if inode:
            start = offset + _HEADER.size
            names.append(os.fsdecode(raw[start:start + name_length]))
        offset += record
    return names, os.lseek(fd, 0, os.SEEK_CUR)


class OpenListing:
    """One directory's listing while a tick works on it."""

    def __init__(self, path, listing):
        self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        self.listing = listing
        self.position = None        # None until the saved position is verified

    def close(self):
        os.close(self.fd)

    def _block(self, position, budget):
        size = min(MAX_BLOCK, budget * MIN_RECORD)
        names, after = read_block(self.fd, position, size)
        return len(names), [n for n in names if n not in (".", "..")], after

    def more(self, budget):
        """(entries read, names), reading at most ``budget`` entries.

        Names is None at the end of the directory and empty when the budget is
        too small to get further.
        """
        used = 0
        marks = self.listing["marks"]
        while self.position is None:
            if not marks:
                self.position = 0
                break
            anchors = set(marks[-1][1])
            position = marks[-2][0] if len(marks) > 1 else 0
            for _ in range(RESUME_BLOCKS):
                if budget - used < MIN_BUDGET:
                    return used, []
                count, names, position = self._block(position, budget - used)
                used += count
                if not count:
                    break
                seen = [i for i, name in enumerate(names) if name in anchors]
                if seen:
                    self.position = position
                    self.listing["back"] = 1
                    fresh = names[seen[-1] + 1:]
                    if fresh:
                        marks.append([position, fresh[-ANCHORS:]])
                        return used, fresh
                    break
            if self.position is None:
                del marks[-self.listing["back"]:]
                self.listing["back"] *= 2
        while budget - used >= MIN_BUDGET:
            count, names, self.position = self._block(self.position, budget - used)
            used += count
            if not count:
                return used, None
            if names:
                marks.append([self.position, names[-ANCHORS:]])
                return used, names
        return used, []
