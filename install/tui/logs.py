"""Following a log as it is written: its last lines, then each line as it
ends, numbered from the file's first. A file that shrinks under the reader
(truncated) is read again from its start, and one replaced at its path
(rotated, or rewritten whole, as the app trims the server's log) is read to
its end before the new one is opened: either is said in a line of its own,
so the position is never lost silently. Bytes that are not UTF-8 read as
U+FFFD."""

from __future__ import annotations

import os
from dataclasses import dataclass

# The bytes read back from a file's end for its last lines, at a time.
BLOCK = 64 * 1024


@dataclass(frozen=True)
class Line:
    # The line's number in its file, from 1; None for a note of the
    # reader's own (a truncation, a replacement, a missing file).
    number: int | None
    text: str


def _decode(data):
    return data.decode("utf-8", errors="replace")


class Tail:
    """A log at a path, followed (the module's rule)."""

    def __init__(self, path):
        self.path = os.fspath(path)
        self.file = None
        self.identity = None
        self.offset = 0
        self.number = 0
        self.partial = b""
        self.missing_said = False

    def close(self):
        if self.file is not None:
            self.file.close()
            self.file = None

    def _open(self):
        try:
            file = open(self.path, "rb")
        except OSError:
            return False
        status = os.fstat(file.fileno())
        self.close()
        self.file, self.identity = file, (status.st_dev, status.st_ino)
        self.offset, self.number, self.partial = 0, 0, b""
        return True

    def start(self, count):
        """The file's last `count` lines, which the next poll follows; a
        note where there is no file yet."""
        if not self._open():
            self.missing_said = True
            return [Line(None, f"{self.path} does not exist yet; waiting for it")]
        size = os.fstat(self.file.fileno()).st_size
        # Back from the end, a block at a time, until count lines are read.
        begin, data = size, b""
        while begin > 0 and data.count(b"\n") <= count:
            begin = max(0, begin - BLOCK)
            self.file.seek(begin)
            data = self.file.read(size - begin)
        if begin > 0:
            data = data[data.index(b"\n") + 1 :] if b"\n" in data else b""
            begin = size - len(data)
        # The lines before the window, counted a block at a time.
        self.file.seek(0)
        counted, before = 0, 0
        while counted < begin:
            block = self.file.read(min(BLOCK * 16, begin - counted))
            if not block:
                break
            before += block.count(b"\n")
            counted += len(block)
        self.number = before
        self.offset = begin
        self.file.seek(begin)
        lines = self._lines(self.file.read(size - begin))
        self.offset = size
        return lines[-count:] if count else []

    def _lines(self, data):
        """The whole lines of `data` after what an earlier read left of a
        line, numbered; the rest kept for the next read."""
        data = self.partial + data
        *whole, self.partial = data.split(b"\n")
        lines = []
        for raw in whole:
            self.number += 1
            lines.append(Line(self.number, _decode(raw.removesuffix(b"\r"))))
        return lines

    def pending(self):
        """The line being written, not ended yet; None without one."""
        return _decode(self.partial) if self.partial else None

    def poll(self):
        """The lines written since the last call, with a note of each
        truncation or replacement (the module's rule)."""
        if self.file is None:
            if not self._open():
                return []
            note = [Line(None, f"{self.path} appeared; reading it")]
            self.missing_said = False
            return note + self._read()
        lines = []
        size = os.fstat(self.file.fileno()).st_size
        if size < self.offset:
            lines.append(
                Line(
                    None,
                    f"log truncated to {size} bytes; reading it again from its start",
                )
            )
            self.offset, self.number, self.partial = 0, 0, b""
        lines += self._read()
        try:
            status = os.stat(self.path)
        except OSError:
            return lines
        if (status.st_dev, status.st_ino) != self.identity:
            # The old file is read to its end above; the new one whole.
            if self.partial:
                lines += [Line(self.number + 1, _decode(self.partial))]
            self._open()
            lines.append(Line(None, "log replaced at its path; reading the new file"))
            lines += self._read()
        return lines

    def _read(self):
        self.file.seek(self.offset)
        data = self.file.read()
        self.offset += len(data)
        return self._lines(data)
