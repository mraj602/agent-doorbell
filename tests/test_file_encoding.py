"""Doorbell's own files are UTF-8, whatever the system code page is (cp1252 and the like on
Windows). Each case runs in a child Python whose default encoding isn't UTF-8."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRELUDE = """\
import contextlib, io, locale
from pathlib import Path
assert locale.getpreferredencoding(False).lower() not in ("utf-8", "utf8")
"""


def run_in_code_page(code, home):
    env = {**os.environ, "DOORBELL_HOME": str(home), "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0",
           "LC_ALL": "C", "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    r = subprocess.run([sys.executable, "-c", PRELUDE + code], env=env, cwd=home, capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")


def test_config_yaml_is_read_and_rewritten_as_utf8(tmp_path):
    (tmp_path / "config.yaml").write_text('send_footer: " \u0141\U0001F916"\n', encoding="utf-8")
    run_in_code_page("""
from doorbell import cli, config
assert config.load()["send_footer"] == " \\u0141\\U0001F916"
with contextlib.redirect_stdout(io.StringIO()):
    cli.main(["config", "set", "team_size", "3"])
assert config.load()["send_footer"] == " \\u0141\\U0001F916"
""", tmp_path)


def test_init_agent_with_non_latin_owner_and_name(tmp_path):
    run_in_code_page("""
from doorbell import agentkit, cli, folder
name, owner = "\\u0430\\u0433\\u0435\\u043d\\u0442", "\\u0141ukasz"
with contextlib.redirect_stdout(io.StringIO()):
    agentkit.init_agent("a", name=name, owner=owner)
assert owner in Path("a/AGENTS.md").read_text(encoding="utf-8")
assert cli.folder_agent({"cwd": "a"}) == name
assert cli.agent_name_in("a", cli.parse_args(["dispatch", "--dir", "a"])) == name
assert folder.is_agent_folder("a", name)
""", tmp_path)


def test_a_byte_order_mark_is_not_part_of_the_agent_name(tmp_path):
    """Windows editors and PowerShell 5 (`Set-Content -Encoding utf8`) start a file with one. With it
    in the name, the plugin's hooks ack nothing."""
    (tmp_path / ".doorbell-agent").write_bytes(b"\xef\xbb\xbfoncall\r\n")
    run_in_code_page("""
import os
from doorbell import cli, folder
assert cli.folder_agent({"cwd": "."}) == "oncall"
assert cli.agent_name(cli.parse_args(["wait"])) == "oncall"
assert cli.agent_name_in(".", cli.parse_args(["dispatch"])) == "oncall"
assert folder.is_agent_folder(os.getcwd(), "oncall")
""", tmp_path)
