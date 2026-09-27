# feature_ids: PRO-03
"""Registered thought-tag splitter, tolerant of a tag spanning wire chunks."""


class ThoughtTagSplitter:
    def __init__(self, tag="think"):
        self.open, self.close = "<" + tag + ">", "</" + tag + ">"
        self.buffer, self.inside = "", False

    def feed(self, text):
        self.buffer += text
        result = []
        while self.buffer:
            marker = self.close if self.inside else self.open
            at = self.buffer.find(marker)
            if at >= 0:
                if at:
                    result.append(("reasoning" if self.inside else "text", self.buffer[:at]))
                self.buffer = self.buffer[at + len(marker):]
                self.inside = not self.inside
                continue
            keep = next((n for n in range(min(len(marker) - 1, len(self.buffer)), 0, -1)
                         if marker.startswith(self.buffer[-n:])), 0)
            ready = self.buffer[:-keep] if keep else self.buffer
            if ready:
                result.append(("reasoning" if self.inside else "text", ready))
            self.buffer = self.buffer[-keep:] if keep else ""
            break
        return result

    def finish(self):
        result = [("reasoning" if self.inside else "text", self.buffer)] if self.buffer else []
        self.buffer = ""
        return result


def tagged_text(b, doc, text, path, cid, stable):
    splitter = ThoughtTagSplitter(b.profile.think_tag)
    values = splitter.feed(text) + splitter.finish()
    if splitter.inside:
        b.reasons.append("reasoning_tag_unclosed")
    for i, (kind, value) in enumerate(values):
        state = b.part(cid, stable + f"/tag/{i}", kind, doc.ref(path))
        if kind == "reasoning":
            state.payload["visibility"] = "plain"
        b.field(state, "content", value, doc.ref(path))
    return None
