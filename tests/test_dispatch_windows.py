"""`doorbell dispatch -- claude ...` on Windows, where npm installs `claude` as claude.cmd. Windows
is faked: os.name, the PATH lookup, and CreateProcess, which adds only .exe to a bare name."""
import ntpath
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from doorbell import cli, runner

SHIM = r"C:\Users\Sam Doe\AppData\Roaming\npm\claude.CMD"


def test_a_cmd_shim_on_path_is_started(monkeypatch, tmp_path):
    started = []

    def create_process(cmd, **kw):
        if not ntpath.splitext(cmd[0])[1]:
            raise FileNotFoundError(cmd[0])
        started.append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runner, "ensure_registered", lambda name, folder: None)
    monkeypatch.setattr(runner, "open_seqs", lambda name: set())
    monkeypatch.setattr(cli, "wait", lambda name, **kw: {"pending": 1})
    with monkeypatch.context() as m, pytest.raises(SystemExit) as done:
        m.setattr(shutil, "which", {"claude": SHIM}.get)
        m.setattr(subprocess, "run", create_process)
        folder = str(tmp_path)
        m.setattr(runner.os, "name", "nt")
        runner.dispatch("a", ["claude", "-p", "/agent-doorbell:handle"], folder, 60, once=True)
    assert done.value.code == 0
    assert started == [[SHIM, "-p", "/agent-doorbell:handle"]]
