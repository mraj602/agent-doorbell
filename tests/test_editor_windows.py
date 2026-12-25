"""`doorbell review` [e]dit starts $VISUAL/$EDITOR on Windows too. Windows is faked: os.name, the
PATH lookup and the process start."""
import shutil
import subprocess

import pytest

from doorbell import owner

CODE = r"C:\Program Files\Microsoft VS Code\bin\code.cmd"
NPP = r"C:\Program Files\Notepad++\notepad++.exe"


def started(monkeypatch, editor, found=lambda name: None, files=()):
    """The argv edit_text() starts for this $EDITOR on a fake Windows, without the draft's path."""
    argv = []
    with monkeypatch.context() as m:
        m.delenv("VISUAL", raising=False)
        m.setenv("EDITOR", editor)
        m.setattr(shutil, "which", found)
        m.setattr(subprocess, "run", lambda cmd, **kw: argv.extend(cmd) or subprocess.CompletedProcess(cmd, 0))
        real_isfile = owner.os.path.isfile
        m.setattr(owner.os.path, "isfile", lambda p: p in files or real_isfile(p))
        m.setattr(owner.os, "name", "nt")
        owner.edit_text("draft")
    return argv[:-1]


@pytest.mark.parametrize("editor, expected", [
    # quoted, as a path with spaces has to be
    (f'"{CODE}" --wait', [CODE, "--wait"]),
    # not quoted, but the whole value is one file
    (NPP, [NPP]),
])
def test_a_path_with_spaces(monkeypatch, editor, expected):
    assert started(monkeypatch, editor, files=(NPP,)) == expected


def test_a_cmd_shim_on_path(monkeypatch):
    """`code` is code.cmd: Windows finds only .exe files by bare name."""
    found = {"code": CODE}.get
    assert started(monkeypatch, "code --wait", found=found) == [CODE, "--wait"]
