# feature_ids: TOOL-03, TOOL-05
"""Registered normalizations over bounded random-access Unicode windows."""
from functools import lru_cache
import re

from ccwa.analysis.errors import UUID

DATE_HEAD = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TIME_HEAD = re.compile(r"T[0-9]{2}:[0-9]{2}:[0-9]{2}")
ZONE = re.compile(r"[+-][0-9]{2}:[0-9]{2}")
REQUEST = re.compile(r"request[-_ ]?id", re.I)


def word(char):
    return bool(char) and (char.isalnum() or char == "_")


class Reader:
    def __init__(self, read, length, checkpoint=None, *, block_size=4096):
        self.read, self.length, self.checkpoint = read, length, checkpoint
        self.block_size = block_size
        self.block = lru_cache(maxsize=4)(self._block)

    def _block(self, number):
        if self.checkpoint:
            self.checkpoint()
        offset = number*self.block_size
        return self.read(offset, min(self.block_size, self.length-offset)) if offset < self.length else ""

    def char(self, offset):
        if not 0 <= offset < self.length:
            return ""
        return self.block(offset//self.block_size)[offset % self.block_size]

    def span(self, start, end):
        while start < end:
            block = self.block(start//self.block_size)
            value = block[start % self.block_size:min(len(block), start % self.block_size+end-start)]
            yield value
            start += len(value)

    def peek(self, offset, length):
        return "".join(self.span(offset, min(self.length, offset+length)))


def date_end(reader, offset):
    if not DATE_HEAD.fullmatch(reader.peek(offset, 10)):
        return None
    end = offset+10
    if reader.char(end) == "T" and TIME_HEAD.fullmatch(reader.peek(end, 9)):
        end += 9
        if reader.char(end) == "." and reader.char(end+1).isascii() and reader.char(end+1).isdigit():
            end += 1
            while reader.char(end).isascii() and reader.char(end).isdigit():
                end += 1
        if reader.char(end) == "Z":
            end += 1
        elif ZONE.fullmatch(reader.peek(end, 6)):
            end += 6
        else:
            end = offset+10
    return None if word(reader.char(end)) else end


def segments(reader, *, kind="prompt"):
    position = 0
    while position < reader.length:
        char = reader.char(position)
        boundary = not word(reader.char(position-1))
        if kind == "error" and char.lower() == "r":
            match = REQUEST.match(reader.peek(position, 11))
            if match:
                end = position+len(match.group())
                while reader.char(end).isspace():
                    end += 1
                if reader.char(end) in (":", "="):
                    end += 1
                    while reader.char(end).isspace():
                        end += 1
                    start = end
                    while reader.char(end) and (reader.char(end).isascii() and reader.char(end).isalnum() or reader.char(end) in "_-"):
                        end += 1
                    if end > start:
                        yield from reader.span(position, start)
                        yield "<request_id>"
                        position = end
                        continue
        if boundary and kind == "prompt" and char in "0123456789":
            end = date_end(reader, position)
            if end:
                yield "<date>"
                position = end
                continue
        if boundary and char in "0123456789abcdefABCDEF":
            uuid = reader.peek(position, 36)
            if UUID.fullmatch(uuid) and not word(reader.char(position+36)):
                yield "<uuid>"
                position += 36
                continue
        if boundary and char in "0123456789abcdefABCDEF":
            end, hexadecimal, digits = position, True, True
            while word(reader.char(end)):
                value = reader.char(end)
                hexadecimal = hexadecimal and value in "0123456789abcdefABCDEF"
                digits = digits and value in "0123456789"
                end += 1
            if hexadecimal and end-position >= 16:
                yield "<hex>"
            elif kind == "error" and digits and end-position >= 6:
                yield "<number>"
            else:
                yield from reader.span(position, end)
            position = end
            continue
        yield char
        position += 1


def normalized_chunks(reader, *, kind="prompt"):
    pending = ""
    for value in segments(reader, kind=kind):
        pending += value
        while len(pending) >= 4096:
            yield pending[:4096]
            pending = pending[4096:]
    if pending:
        yield pending
