"""The service gets the whole PATH of the shell that installed it."""
from doorbell import service


def test_systemd_path_with_spaces_percent_and_quotes(monkeypatch):
    monkeypatch.setenv("PATH", '/usr/bin:/mnt/c/Program Files/x:/opt/100%/a"b:/c\\d:/e$f')
    unit = service.systemd_unit(service.units(None, None, [])["doorbelld"])
    assert 'Environment="PATH=/usr/bin:/mnt/c/Program Files/x:/opt/100%%/a\\"b:/c\\\\d:/e$f"\n' in unit


def test_a_newline_in_path_adds_no_directive(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/x\nExecStartPre=/tmp/evil")
    unit = service.systemd_unit(service.units(None, None, [])["doorbelld"])
    assert "\nExecStartPre" not in unit and 'Environment="PATH=/usr/bin:/x\\nExecStartPre=/tmp/evil"\n' in unit
