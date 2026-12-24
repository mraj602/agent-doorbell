"""Subscription values of the wrong type are refused or understood, never silently misread."""
import pytest

from doorbell.folder import load_sub


@pytest.mark.parametrize("word,value", [("no", False), ("off", False), ("FALSE", False), ("yes", True), ("on", True)])
def test_sub_set_understands_yes_and_no(env, word, value):
    name = env.register({"dms": "none"})
    res = env.cli("sub", "set", "mentions_of_me", word, "--name", name)
    assert f'"mentions_of_me": {str(value).lower()}' in res.stdout


@pytest.mark.parametrize("args", [("set", "mentions_of_me", "nope"), ("set", "group_dms"),
                                  ("remove", "dms", "all"), ("set", "dms", "all", "none")])
def test_sub_refuses_what_it_cannot_read(env, args):
    name = env.register({"dms": "none"})
    r = env.cli("sub", *args, "--name", name, check=False)
    assert r.returncode != 0 and args[1] in r.stderr
    assert env.agent(name)["sub"] == {"dms": "none"}


@pytest.mark.parametrize("line", ["everyone_in: C012ABCDEF", "allow_bots: B012ABCDEF", "users: U012ABCDEF",
                                  'mentions_of_me: "no"', "channels: [1]"])
def test_register_refuses_a_value_of_the_wrong_type(env, tmp_path, line):
    f = tmp_path / "sub.yaml"
    f.write_text(line + "\n")
    with pytest.raises(SystemExit, match=line.split(":")[0]):
        env.call("register", name="typed", sub=load_sub(f))
    assert env.agent("typed") is None


def test_adding_to_a_single_value_stored_by_an_earlier_version(env):
    import json
    import sqlite3
    name = env.register({"dms": "none"})
    db = sqlite3.connect(env.home / "doorbell.db", timeout=10)
    db.execute("UPDATE agents SET sub_json=? WHERE name=?",
               (json.dumps({"dms": "none", "allow_bots": "B012ABCDEF"}), name))
    db.commit()
    db.close()
    env.cli("sub", "add", "allow_bots", "B034ABCDEF", "--name", name)
    assert env.agent(name)["sub"]["allow_bots"] == ["B012ABCDEF", "B034ABCDEF"]
