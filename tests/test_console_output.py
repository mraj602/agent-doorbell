"""Printing a name or path that the console's code page can't show must not crash the command."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_init_agent_output_redirected_in_a_western_code_page(tmp_path):
    """What an agent sees on Windows: stdout is a pipe in cp1252."""
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "DOORBELL_HOME": str(tmp_path / "state"),
           "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    r = subprocess.run([sys.executable, "-m", "doorbell", "init-agent", "agent",
                        "--name", "\u0434\u0435\u0436\u0443\u0440\u043d\u044b\u0439"],
                       env=env, cwd=tmp_path, capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    out = r.stdout.decode("cp1252")
    assert "\\u0434" in out and "Next:" in out
    assert (tmp_path / "agent" / "sub.yaml").exists()
