# feature_ids: PRO-01, PRO-04
"""Zstandard frame-boundary validator (RFC 8878); never expands payloads."""
from ccwa.protocol.types import ParseStop


class FrameTracker:
    def __init__(self):
        self.buffer = bytearray()
        self.stage = "magic"
        self.remaining = 0
        self.checksum = False
        self.last = False
        self.frames = 0

    @property
    def complete(self):
        return self.frames > 0 and self.stage == "magic" and not self.buffer

    def feed(self, data):
        self.buffer.extend(data)
        while True:
            if self.remaining:
                count = min(self.remaining, len(self.buffer))
                del self.buffer[:count]
                self.remaining -= count
                if self.remaining:
                    return
                if self.stage == "payload":
                    self.stage = "checksum" if self.last else "block"
                elif self.stage == "skip":
                    self.frames += 1
                    self.stage = "magic"
            if self.stage == "magic":
                if len(self.buffer) < 4:
                    return
                magic = int.from_bytes(self.buffer[:4], "little")
                del self.buffer[:4]
                if magic == 0xFD2FB528:
                    self.stage = "header"
                elif magic & 0xFFFFFFF0 == 0x184D2A50:
                    self.stage = "skip_size"
                else:
                    raise ParseStop("invalid_zstd_frame")
            elif self.stage == "skip_size":
                if len(self.buffer) < 4:
                    return
                self.remaining = int.from_bytes(self.buffer[:4], "little")
                del self.buffer[:4]
                self.stage = "skip"
                if not self.remaining:
                    self.frames += 1
                    self.stage = "magic"
            elif self.stage == "header":
                if not self.buffer:
                    return
                descriptor = self.buffer[0]
                if descriptor & 8:
                    raise ParseStop("invalid_zstd_frame")
                single = bool(descriptor & 32)
                size = (1 if single else 0, 2, 4, 8)[descriptor >> 6]
                size += (0, 1, 2, 4)[descriptor & 3] + (0 if single else 1) + 1
                if len(self.buffer) < size:
                    return
                self.checksum = bool(descriptor & 4)
                del self.buffer[:size]
                self.stage = "block"
            elif self.stage == "block":
                if len(self.buffer) < 3:
                    return
                word = int.from_bytes(self.buffer[:3], "little")
                del self.buffer[:3]
                self.last = bool(word & 1)
                kind, size = (word >> 1) & 3, word >> 3
                if kind == 3 or size > 128 * 1024:
                    raise ParseStop("invalid_zstd_block")
                self.remaining = 1 if kind == 1 else size
                self.stage = "payload"
                if not self.remaining:
                    self.stage = "checksum" if self.last else "block"
            elif self.stage == "checksum":
                if self.checksum:
                    if len(self.buffer) < 4:
                        return
                    del self.buffer[:4]
                self.frames += 1
                self.stage = "magic"
            elif not self.buffer:
                return
