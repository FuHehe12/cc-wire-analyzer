"""Versioned protocol shapes. All bodies and identifiers are synthetic."""
from dataclasses import dataclass
from typing import Callable

import pytest

from ccwa.timeline import types
from ccwa.timeline.service import rebuild
from test_claude_observed_identity import child_case
from test_thread_identity import opencode
from test_timeline_indexed import compare
from test_timeline_review_r2 import changed_loop, chat_loop


@dataclass(frozen=True)
class Sample:
    client: str
    version: str
    source: str
    build: Callable
    threads: int


SAMPLES = [
    Sample("claude_code", "2.1.296", "observed headers, synthetic IDs and handbacks",
           lambda: child_case(2), 3),
    Sample("claude", "2.1.280", "synthetic compacted tool history",
           lambda: changed_loop(compact=True), 1),
    Sample("claude", "2.1.280", "synthetic ambiguous duplicate call across compaction",
           lambda: changed_loop(compact=True, duplicate=True), 1),
    Sample("dsh", "0.1.5-rc.2", "synthetic SSE without echoed reasoning", chat_loop, 1),
    Sample("opencode", "2.0.15", "synthetic native parent and child headers",
           lambda: [opencode(1, "parent"), opencode(2, "child", "parent")], 2),
]


@pytest.mark.parametrize("sample", SAMPLES, ids=[f"{s.client}-{s.version}-{s.source}" for s in SAMPLES])
def test_versioned_evidence_agrees_and_rules_do_not_rename_threads(sample, tmp_path, monkeypatch):
    steps = sample.build()
    assert {(s.client, s.client_version) for s in steps} == {(sample.client, sample.version)}
    def addresses(items):
        rows = rebuild(items).thread_by_step
        return {sid: row["thread_id"] for sid, row in rows.items()}
    original = addresses(steps)
    assert len(set(original.values())) == sample.threads
    compare(tmp_path, steps)
    monkeypatch.setattr(types, "RULE_VERSION", "synthetic-later-revision")
    reversed_steps = list(reversed(steps))
    assert addresses(reversed_steps) == original
    compare(tmp_path, reversed_steps)
