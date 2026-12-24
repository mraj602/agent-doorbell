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
