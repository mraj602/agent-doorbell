"""A mistake on the command line gets one `error:` line, not a traceback."""
import pytest


@pytest.mark.parametrize("args,says", [
    (["config", "get", "nope"], "unknown key 'nope'"),
    (["register", "--name", "x", "--sub", "missing.yaml"], "missing.yaml"),
    (["register", "--name", "x", "--sub", "bad.yaml"], "bad.yaml"),
    (["draft", "1", "--name", "x", "--text-file", "missing.txt"], "missing.txt"),
    (["dispatch", "--name", "x", "--handoff", "true", "--handoff-ok", "zero"], "zero"),
])
def test_one_error_line(env, args, says):
    (env.home / "bad.yaml").write_text("users: [unclosed\n")
    r = env.cli(*args, check=False)
    assert r.returncode == 1
    assert r.stderr.startswith("error: ") and says in r.stderr and "Traceback" not in r.stderr
