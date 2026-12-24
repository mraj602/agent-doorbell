"""A message within the length limit is accepted whatever its characters take on the wire."""
import pytest


@pytest.mark.parametrize("text", ["न" * 12000, "😀" * 12000], ids=["devanagari", "emoji"])
def test_longest_draft_in_a_non_latin_script(env, alice, text):
    dm = env.mock.add_dm(alice)
    env.mock.post(dm, "old", user=alice)
    name = env.register({"dms": "all"})
    env.settle(dm)
    env.mock.post(dm, "write me an essay", user=alice)
    seq = env.wait_items(name)[0]["seq"]
    res = env.cli("draft", seq, "--name", name, "--text-file", "-", stdin=text)
    assert '"draft"' in res.stdout
    assert env.call("drafts")["drafts"][-1]["text"] == text


@pytest.mark.parametrize("n,says", [(12001, "longer than 12000"), (100000, "too long")])
def test_a_longer_message_gets_a_clear_error(env, n, says):
    name = env.register({"dms": "none"})
    r = env.cli("draft", 1, "--name", name, "--text-file", "-", stdin="😀" * n, check=False)
    assert r.returncode == 1 and r.stderr.startswith("error: ") and says in r.stderr
