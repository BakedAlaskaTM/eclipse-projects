"""Read the driver's login from a TrackMania replay (.Replay.Gbx) given as bytes.

The login sits in the replay's uncompressed header, in header chunk 0x03093000 ("basic"),
so no LZO decompression is needed.

Header chunk 0x03093000 layout:
    uint32  chunk version
    (version >= 4 and != 9999)
        Id      map UID          \
        Id      map environment   > map ident
        Id      map author       /
        int32   record time (ms)
        string  player nickname
    (version >= 6)
        string  player login

Usage as a module:
    from replay_login import get_replay_login
    login = get_replay_login(open("x.Replay.Gbx", "rb").read())

Usage from the command line:
    python replay_login.py SampleReplays -o SampleReplays/logins.txt
"""

from __future__ import annotations

import struct
from typing import BinaryIO

# CGameCtnReplayRecord, plus the old class ID some TMF replays still carry
REPLAY_CLASS_IDS = {0x03093000, 0x2407E000}
BASIC_HEADER_CHUNK_IDS = {0x03093000, 0x2407E000}


class GbxFormatError(ValueError):
    """The data is not a replay Gbx this script can read."""


class _Reader:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else min(end, len(data))
        self.id_version_read = False
        self.ids: list[str] = []

    def _take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > self.end:
            raise GbxFormatError(f"unexpected end of data at offset {self.pos} (wanted {n} bytes)")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def u16(self) -> int:
        return struct.unpack("<H", self._take(2))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self._take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self._take(4))[0]

    def string(self) -> str:
        length = self.i32()
        return self._take(length).decode("utf-8", errors="replace")

    def id(self) -> str:
        """Read a Gbx Id (lookback string)."""
        if not self.id_version_read:
            version = self.u32()
            if version != 3:
                raise GbxFormatError(f"unsupported Id version {version}")
            self.id_version_read = True

        index = self.u32()
        if index == 0xFFFFFFFF:
            return ""
        if index & 0xC0000000:
            if index & 0x3FFFFFFF == 0:  # new string
                value = self.string()
                self.ids.append(value)
                return value
            number = index & 0x3FFFFFFF  # reference to an earlier string, 1-based
            if number > len(self.ids):
                raise GbxFormatError(f"Id back-reference {number} out of range")
            return self.ids[number - 1]
        return f"#{index}"  # numeric collection ID, no string stored


def _to_bytes(data: bytes | bytearray | memoryview | BinaryIO) -> bytes:
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    if hasattr(data, "read"):
        return data.read()
    raise TypeError(f"expected bytes or a binary stream, got {type(data).__name__}")


def get_replay_login(data: bytes | bytearray | memoryview | BinaryIO) -> str | None:
    """Return the driver's login from replay Gbx bytes (or a binary stream).

    Returns None when the replay header has no login (header chunk version below 6,
    or version 9999). Raises GbxFormatError when the data is not a readable replay Gbx.
    """
    data = _to_bytes(data)
    r = _Reader(data)

    if r._take(3) != b"GBX":
        raise GbxFormatError("missing GBX magic")

    version = r.u16()
    if version < 6:
        raise GbxFormatError(f"Gbx version {version} has no header chunks to read the login from")

    fmt = r._take(4)
    if fmt[0:1] != b"B":
        raise GbxFormatError(f"only binary Gbx is supported (format {fmt!r})")

    class_id = r.u32()
    if class_id not in REPLAY_CLASS_IDS:
        raise GbxFormatError(f"class 0x{class_id:08X} is not a replay")

    user_data_size = r.i32()
    if user_data_size <= 0:
        raise GbxFormatError("replay has no header user data")
    user_data_end = r.pos + user_data_size

    chunk_count = r.i32()
    if not 0 <= chunk_count <= 255:
        raise GbxFormatError(f"implausible header chunk count {chunk_count}")

    table = [(r.u32(), r.u32() & 0x7FFFFFFF) for _ in range(chunk_count)]

    pos = r.pos
    for chunk_id, size in table:
        if chunk_id in BASIC_HEADER_CHUNK_IDS:
            return _read_basic_chunk(data, pos, pos + size)
        pos += size
        if pos > user_data_end:
            raise GbxFormatError("header chunk table exceeds user data size")

    raise GbxFormatError("replay header has no basic chunk 0x03093000")


def _read_basic_chunk(data: bytes, start: int, end: int) -> str | None:
    r = _Reader(data, start, end)
    chunk_version = r.u32()
    if chunk_version < 6 or chunk_version == 9999:
        return None

    r.id()        # map UID
    r.id()        # map environment
    r.id()        # map author
    r.i32()       # record time
    r.string()    # player nickname
    return r.string()  # player login
