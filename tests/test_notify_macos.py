"""The macOS notification: the message is an argument to an AppleScript, never part of its source,
so no character in it can end the script or break its syntax. macOS is faked: only osascript is
"installed"."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from doorbell import daemon, store

SCRIPT = ["osascript", "-e", "on run argv",
          "-e", 'display notification (item 1 of argv) with title "doorbell"', "-e", "end run"]


@pytest.mark.parametrize("msg, argument", [
    # the alert for `doorbell sub add` has a dash, and names need not be Latin
    ("\u0434\u0435\u0436\u0443\u0440: add users \u2014 on call",) * 2,
    ('a \u201d & (do shell script "id") & \u201c \\ b',) * 2,
    ("-e: add users", " -e: add users"),
])
def test_the_message_is_passed_beside_the_script(monkeypatch, msg, argument):
    started = []
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/osascript" if name == "osascript" else None)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
    d = SimpleNamespace(db=store.connect(":memory:"), cfg={"notify": True, "notify_command": []})
    daemon.Daemon.notify_desktop(d, msg)
    assert started == [SCRIPT + [argument]]
