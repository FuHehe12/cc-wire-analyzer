# feature_ids: APP-03, APP-04, NFR-02
"""双击启动的窗口程序标准句柄无效时，入口不能崩溃（0.5 打包后首次原生窗口测试发现）。"""
import os
import sys

from ccwa.app import stdio


def test_invalid_std_handles_fall_back_to_devnull(monkeypatch):
    for name in ("stdin", "stdout", "stderr"):
        monkeypatch.setattr(sys, name, None)
    monkeypatch.setattr(stdio, "redirected_fd", lambda number: os.dup(0) if False else 99999)

    def broken_fdopen(fd, mode, buffering=0):
        raise OSError(6, "invalid handle")
    monkeypatch.setattr(os, "fdopen", broken_fdopen)
    stdio.configure()
    sys.stdout.write("x")
    sys.stderr.write("x")
    assert sys.stdin.read() == ""
