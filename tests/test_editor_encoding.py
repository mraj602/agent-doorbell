"""`doorbell review` [e]dit: the draft goes to the editor and back as UTF-8, not in the system code
page. Runs in a child Python whose default encoding isn't UTF-8, as on Windows."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# An "editor" that works on bytes: it checks the draft arrived as UTF-8, then saves it the way
# Notepad can, with a byte order mark.
EDITOR = """\
import sys
p = sys.argv[1]
draft = open(p, "rb").read().decode("utf-8")
open(p, "wb").write(b"\\xef\\xbb\\xbf" + (draft + " \\u0434\\u0430").encode("utf-8"))
"""

CHILD = """\
import locale, os, sys
from doorbell import owner
assert locale.getpreferredencoding(False).lower() not in ("utf-8", "utf8")
os.environ.pop("VISUAL", None)
os.environ["EDITOR"] = sys.executable + " editor.py"
assert owner.edit_text("Sure \\U0001F44D \\u0141") == "Sure \\U0001F44D \\u0141 \\u0434\\u0430"
"""


def test_editing_a_draft_keeps_every_character(tmp_path):
    (tmp_path / "editor.py").write_text(EDITOR, encoding="utf-8")
    env = {**os.environ, "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "C",
           "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    r = subprocess.run([sys.executable, "-c", CHILD], env=env, cwd=tmp_path, capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
