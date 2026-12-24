"""The launchd plist stays valid XML for any agent name or home folder (`service print` needs no Mac)."""
import plistlib
from pathlib import Path

from doorbell import service


def test_ampersand_and_angle_brackets_are_escaped(monkeypatch, tmp_path):
    home = tmp_path / "Tom & <Jerry>"
    monkeypatch.setattr(Path, "home", lambda: home)
    u = service.units("r&d", str(tmp_path / "R&D"), [], handoff="true")["doorbell-dispatch-r&d"]
    label = "dev.agent-doorbell.doorbell-dispatch-r&d"
    plist = plistlib.loads(service.launchd_plist(label, u).encode("utf-8"))
    assert plist["Label"] == label
    assert plist["StandardOutPath"] == plist["StandardErrorPath"] == str(home / f"Library/Logs/{label}.log")
    assert plist["ProgramArguments"] == u["argv"]
