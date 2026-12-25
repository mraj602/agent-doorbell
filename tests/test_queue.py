"""The agent-facing protocol: register, wait, inbox --claim, ack, observed acks, leases."""
import json
import os
import time

import pytest
import yaml

from conftest import until


def texts(item):
    return [m["text"] for m in item["messages"]]


def test_register_with_sub_yaml_via_cli(env, alice, tmp_path):
    ch = env.mock.add_channel("reg")
    (tmp_path / "sub.yaml").write_text(yaml.safe_dump({"dms": "none", "channels": [ch], "users": [alice]}))
    (tmp_path / ".doorbell-agent").write_text("yaml-agent\n")
    # sub.yaml and the name both come from the current folder
    res = json.loads(env.cli("register", cwd=tmp_path).stdout)
    assert res["created"] is True
    a = res["agent"]
    assert a["name"] == "yaml-agent" and a["status"] == "detached"
    assert a["sub"] == {"dms": "none", "channels": [ch], "users": [alice]}
    assert a["resume_policy"] == "checkpoint"
    again = json.loads(env.cli("register", "--sub", tmp_path / "sub.yaml", "--resume", "now",
                               "--idle-ttl", "120", cwd=tmp_path).stdout)
    assert again["created"] is False
    assert again["agent"]["resume_policy"] == "now" and again["agent"]["idle_ttl"] == 120


def test_register_needs_a_name(env, tmp_path):
    r = env.cli("register", cwd=tmp_path, check=False)
    assert r.returncode != 0 and "--name" in r.stderr


def test_wait_blocks_until_an_item_arrives(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    w = env.popen("wait", "--name", name)
    until(lambda: env.agent(name)["waiters"] == 1, what="waiter connected")
    assert env.agent(name)["status"] == "active"
    assert w.poll() is None
    env.mock.post(dm, "wake up", user=alice)
    out, err = w.communicate(timeout=15)
    assert json.loads(out) == {"pending": 1, "unresolved": 0}, err
    until(lambda: env.agent(name)["status"] == "detached", what="detached after wait returns")


def test_wait_returns_immediately_when_work_is_open(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "queued while nobody listens", user=alice)
    env.wait_items(name, claim=True)
    t = time.time()
    out = json.loads(env.cli("wait", "--name", name).stdout)
    assert out == {"pending": 0, "unresolved": 1} and time.time() - t < 5


def test_inbox_claim_returns_messages_context_and_reply_to(env, alice):
    ch = env.mock.add_channel("ib")
    name = env.register({"dms": "none", "channels": [ch], "users": [alice]})
    env.mock.post(ch, "earlier chatter", user=env.mock.add_user("carol"))
    first = env.mock.post(ch, "alice one", user=alice, files=[{"name": "log.txt"}])
    second = env.mock.post(ch, "alice two", user=alice)
    until(lambda: env.items(name) and len(env.items(name)[0]["messages"]) == 2, what="merged item")
    assert env.items(name)[0]["state"] == "pending"
    it = env.items(name, claim=True)[0]
    assert it["state"] == "claimed" and it["attempt"] == 1 and it["warning"] is None
    assert [m["text"] for m in it["messages"]] == ["alice one", "alice two"]
    m = it["messages"][0]
    assert m["user"] == alice and m["user_name"] == "Alice" and not m["is_me"] and not m["from_agent"]
    assert m["files"] == ["log.txt"]
    assert m["permalink"] == f"https://mock.slack.test/archives/{ch}/p{first.replace('.', '')}"
    assert [c["text"] for c in it["context"]] == ["earlier chatter"]
    assert it["conversation"] == {"channel_id": ch, "kind": "channel", "name": "ib", "with": None}
    assert it["thread_key"] == "main"
    assert it["reply_to"] == {"channel_id": ch, "thread_ts": second}   # channel: reply under the last message
    # an already-claimed item is not claimed again
    again = env.items(name, claim=True)[0]
    assert again["seq"] == it["seq"] and again["attempt"] == 1


def test_inbox_dm_reply_to_has_no_thread(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "hello", user=alice)
    it = env.wait_items(name, claim=True)[0]
    assert it["reply_to"] == {"channel_id": dm, "thread_ts": None}
    assert it["conversation"]["kind"] == "im" and it["conversation"]["with"] == "Alice"


def test_inbox_via_cli_uses_agent_file(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    (tmp_path / ".doorbell-agent").write_text(name)
    env.mock.post(dm, "hello cli", user=alice)
    env.wait_items(name)
    res = json.loads(env.cli("inbox", "--claim", cwd=tmp_path).stdout)
    assert res["agent"] == name and texts(res["items"][0]) == ["hello cli"]
    assert res["items"][0]["state"] == "claimed"


@pytest.mark.parametrize("outcome", ["replied", "drafted", "reacted", "ignored", "escalated", "handled"])
def test_ack_outcomes(env, alice, outcome):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "ack me", user=alice)
    it = env.wait_items(name, claim=True)[0]
    out = json.loads(env.cli("ack", it["seq"], "--name", name, "--outcome", outcome, "--note", "why not").stdout)
    assert out == {"acked": [it["seq"]]}
    assert env.items(name) == []
    r = [x for x in env.resolved() if x["seq"] == it["seq"]]
    assert r == [{"seq": it["seq"], "outcome": outcome, "note": "why not", "agent": name}]
    # acking twice is harmless
    assert env.call("ack", name=name, seqs=[it["seq"]])["acked"] == []


def test_default_ack_outcome_is_handled(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "x", user=alice)
    it = env.wait_items(name)[0]
    env.cli("ack", it["seq"], "--name", name)
    assert [x["outcome"] for x in env.resolved() if x["seq"] == it["seq"]] == ["handled"]


# ---------- observed acks ----------
def test_my_reply_through_an_agent_app_resolves_as_replied(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "question", user=alice)
    it = env.wait_items(name, claim=True)[0]
    env.mock.post(dm, "answer from the agent", user=env.me, app_id="A08SF47R6P4")
    until(lambda: env.items(name) == [], what="observed ack")
    r = [x for x in env.resolved() if x["seq"] == it["seq"]][0]
    assert r["outcome"] == "replied" and "agent app" in r["note"]


def test_my_manual_reply_resolves_as_owner_replied_with_defer(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"}, on_manual_reply="defer")
    env.mock.post(dm, "question", user=alice)
    it = env.wait_items(name)[0]
    env.mock.post(dm, "I'll answer this myself", user=env.me)
    until(lambda: env.items(name) == [], what="observed manual ack")
    assert [x["outcome"] for x in env.resolved() if x["seq"] == it["seq"]] == ["owner_replied"]


def test_my_manual_reply_is_ignored_with_ignore_policy(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"}, on_manual_reply="ignore")
    env.mock.post(dm, "question", user=alice)
    env.wait_items(name)
    reply = env.mock.post(dm, "typed by me", user=env.me)
    env.wait_stored(dm, reply)
    env.settle(dm)
    assert len(env.items(name)) == 1


def test_observed_reply_in_other_thread_does_not_resolve(env, alice):
    ch = env.mock.add_channel("ob")
    name = env.register({"dms": "none", "channels": [ch], "users": [alice]})
    env.mock.post(ch, "top level", user=alice)
    env.wait_items(name)
    other = env.mock.post(ch, "unrelated thread", user=env.mock.add_user("carol"))
    reply = env.mock.post(ch, "me in another thread", user=env.me, thread_ts=other)
    env.wait_stored(ch, reply)
    env.settle(ch)
    assert len(env.items(name)) == 1


# ---------- leases ----------
def test_lease_expiry_redelivers_with_warning_then_goes_stuck(env, alice):
    # the shared daemon runs with a short lease and max_attempts=2 (see FAST in conftest.py)
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "never acked", user=alice)
    env.wait_items(name, claim=True)
    until(lambda: env.items(name)[0]["state"] == "pending", 10, "lease expiry -> pending")
    it = env.items(name, claim=True)[0]
    assert it["attempt"] == 2 and "re-delivered" in it["warning"]
    until(lambda: env.call("status")["stuck"], 10, "stuck after max_attempts")
    stuck = env.call("status")["stuck"][0]
    assert stuck["attempts"] == 2
    assert env.items(name) == []              # stuck items are out of the queue
    assert env.call("retry", seqs=[stuck["seq"]]) == {"requeued": 1}
    assert env.items(name)[0]["state"] == "pending"


def test_unresolved_op_lists_claimed_items(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "x", user=alice)
    it = env.wait_items(name, claim=True)[0]
    assert [i["seq"] for i in env.call("unresolved", name=name)["items"]] == [it["seq"]]
    env.call("ack", name=name, seqs=[it["seq"]])
    assert env.call("unresolved", name=name)["items"] == []


# ---------- deregister ----------
def test_deregister_releases_waiter_and_drops_queue(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "pending when deregistered", user=alice)
    env.wait_items(name)
    # a second agent has a waiter and gets released
    other = env.register({"dms": "none"})
    w = env.popen("wait", "--name", other)
    until(lambda: env.agent(other)["waiters"] == 1, what="waiter connected")
    assert json.loads(env.cli("deregister", "--name", other).stdout) == {"deregistered": other}
    out, _ = w.communicate(timeout=10)
    assert json.loads(out) == {"deregistered": True}
    env.call("deregister", name=name)
    assert env.agent(name) is None and env.agent(other) is None
    with pytest.raises(SystemExit, match="no agent named"):
        env.call("inbox", name=name)
    with pytest.raises(SystemExit, match="no agent named"):
        env.call("deregister", name=name)
    until(lambda: env.call("status")["state"] == "DORMANT", what="dormant")


def test_status_and_log_report_activity(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "x", user=alice)
    env.wait_items(name)
    st = json.loads(env.cli("status", "--verbose").stdout)
    assert st["state"] == "POLLING" and st["identities"][0]["status"] == "ok"
    assert st["agents"][0]["items"] == {"pending": 1}
    assert any(f"{env.me}:{dm}" == p for p in st["poll_set"])
    kinds = {r["kind"] for r in json.loads(env.cli("log").stdout)["log"]}
    assert {"register", "deliver"} <= kinds



def test_ack_by_name_cannot_resolve_another_agents_item(env, alice):
    dm = env.mock.add_dm(alice)
    a = env.register({"dms": "all"})
    b = env.register({"dms": "all"})
    env.mock.post(dm, "for both agents", user=alice)
    item_b = env.wait_items(b)[0]
    env.wait_items(a)
    assert env.call("ack", name=a, seqs=[item_b["seq"]])["acked"] == []
    assert [i["seq"] for i in env.items(b)] == [item_b["seq"]]
    assert env.call("ack", name=b, seqs=[item_b["seq"]])["acked"] == [item_b["seq"]]


@pytest.fixture
def owner_sub(env, monkeypatch, capsys):
    """`doorbell sub` as the owner runs it, in a terminal."""
    from doorbell import cli, config
    monkeypatch.setattr(config, "ENDPOINT", env.endpoint)
    monkeypatch.setattr(cli, "is_owner_terminal", lambda: True)

    def run(*args):
        capsys.readouterr()
        cli.main(["sub", *args])
        return json.loads(capsys.readouterr().out)
    return run


def test_an_agent_can_only_save_a_narrower_subscription(env, alice, bob, tmp_path):
    """No terminal here, as in an agent's shell."""
    sub = tmp_path / "sub.yaml"
    before = f"dms: followed\nusers: [{alice}]\n"
    sub.write_text(before)
    (tmp_path / ".doorbell-agent").write_text("fooled\n")
    env.cli("register", cwd=tmp_path)
    elsewhere = tmp_path / "another-agent"
    elsewhere.mkdir()
    for args in (["add", "users", bob], ["set", "dms", "all"], ["set", "group_dms", "true"], ["add", "allow_bots", "B1"]):
        res = json.loads(env.cli("sub", *args, "--name", "fooled", cwd=elsewhere).stdout)
        assert "saved" not in res and "listening to more was not saved" in res["warning"]
    assert env.agent("fooled")["sub"]["users"] == [alice, bob] and sub.read_text() == before
    # Narrowing is saved, without the users that were only added for now.
    res = json.loads(env.cli("sub", "remove", "users", alice, "--name", "fooled").stdout)
    assert "saved" not in res and yaml.safe_load(sub.read_text()) == {"dms": "followed", "users": []}
    assert "saved" in json.loads(env.cli("sub", "set", "dms", "none", "--name", "fooled").stdout)
    assert "saved" in json.loads(env.cli("sub", "set", "mentions_of_me", "false", "--name", "fooled").stdout)
    env.cli("register", cwd=tmp_path)
    assert env.agent("fooled")["sub"] == {"dms": "none", "users": [], "mentions_of_me": False}


@pytest.mark.skipif(os.name == "nt", reason="making links needs rights on Windows")
def test_sub_never_writes_outside_the_agents_folder(env, alice, owner_sub, tmp_path):
    mine, other = tmp_path / "mine", tmp_path / "other"
    for d, name in ((mine, "linker"), (other, "victim")):
        d.mkdir()
        (d / ".doorbell-agent").write_text(name)
        (d / "sub.yaml").write_text("dms: none\n")
    compose = tmp_path / "compose.yml"
    compose.write_text("services: {}\n")
    env.cli("register", cwd=mine)
    for target in (compose, other / "sub.yaml"):
        before = target.read_text()
        (mine / "sub.yaml").unlink()
        (mine / "sub.yaml").symlink_to(target)
        res = owner_sub("add", "users", alice, "--name", "linker")
        assert "not in the folder of agent linker" in res["warning"]
        assert target.read_text() == before
    # ... nor another agent's file named with `register --sub`
    env.cli("register", "--sub", other / "sub.yaml", cwd=mine)
    assert "not in the folder" in owner_sub("add", "users", alice, "--name", "linker")["warning"]
    assert (other / "sub.yaml").read_text() == "dms: none\n"


def test_sub_change_is_written_to_sub_yaml_and_survives_register(env, alice, bob, owner_sub, tmp_path):
    ch = env.mock.add_channel("persist")
    sub = tmp_path / "sub.yaml"
    sub.write_text("# who to listen to\ndms: none          # all | followed | none\nusers:\n  - " + alice +
                   "\nchannels: []\n")
    (tmp_path / ".doorbell-agent").write_text("persist-agent\n")
    env.cli("register", cwd=tmp_path)
    # from anywhere: the daemon remembers which file the agent registered with
    res = owner_sub("add", "users", bob, "--name", "persist-agent")
    assert res["saved"] == str(sub.resolve()) or res["saved"] == str(sub)
    owner_sub("add", "channels", ch, "--name", "persist-agent")
    owner_sub("set", "group_dms", "true", "--name", "persist-agent")
    text = sub.read_text()
    assert text.startswith("# who to listen to\n") and "# all | followed | none" in text
    assert yaml.safe_load(text) == {"dms": "none", "users": [alice, bob], "channels": [ch], "group_dms": True}
    env.cli("register", cwd=tmp_path)
    assert env.agent("persist-agent")["sub"] == yaml.safe_load(text)
    # without a subscription file, register leaves the subscription alone
    env.cli("register", "--name", "persist-agent")
    assert env.agent("persist-agent")["sub"]["users"] == [alice, bob]


@pytest.mark.parametrize("text", [
    "users: []\n", "users:   # who\n- U1\n- U2\ndms: all\n", "dms: all", "{dms: all, users: [U1]}\n",
    "users: [\n  U1,\n  U2\n]\ndms: all\n", "users: []  # e.g. [\"@alex\"]\n", ""])
def test_save_sub_keeps_the_other_keys(tmp_path, text):
    from doorbell import folder
    path = tmp_path / "sub.yaml"
    path.write_text(text)
    folder.save_sub(str(path), {"users": ["@a b", "U: #x"]}, "users", "a", owner=True)
    assert yaml.safe_load(path.read_text()) == {**(yaml.safe_load(text) or {}), "users": ["@a b", "U: #x"]}


def test_save_sub_keeps_template_comments_and_only_writes_yaml(tmp_path):
    from doorbell import folder
    from doorbell.agentkit import template
    path = tmp_path / "sub.yaml"
    path.write_text(template("sub.yaml"))
    folder.save_sub(str(path), {"users": ["@alex"]}, "users", "a", owner=True)
    assert path.read_text() == template("sub.yaml").replace("users: []", "users: ['@alex']")
    other = tmp_path / "shellrc"
    other.write_text("")
    with pytest.raises(ValueError, match="only a .yaml file"):
        folder.save_sub(str(other), {"allow_bots": ["B1"]}, "allow_bots", "a", owner=True)
    assert other.read_text() == ""


def test_register_tells_the_owner_about_a_new_agent_and_a_changed_subscription(env):
    def told():
        rows = env.db().execute("SELECT kind, detail FROM audit WHERE detail LIKE '%loud-agent%' AND kind='alert' "
                                "ORDER BY ts")
        return [json.loads(r["detail"])["msg"] for r in rows]

    env.register({"dms": "none"}, name="loud-agent")
    assert len(told()) == 1 and "new agent loud-agent" in told()[0]
    env.register({"dms": "none"}, name="loud-agent")
    assert len(told()) == 1   # nothing changed
    env.register({"dms": "all"}, name="loud-agent")
    assert len(told()) == 2 and '"dms": "all"' in told()[1]
    last = env.db().execute("SELECT detail FROM audit WHERE kind='register_update' AND agent='loud-agent' "
                            "ORDER BY ts DESC LIMIT 1").fetchone()
    assert json.loads(last["detail"]) == {"sub": {"dms": "all"}}


def test_register_flags_are_saved_and_an_explicit_flag_wins(env, tmp_path):
    (tmp_path / ".doorbell-agent").write_text("flag-agent\n")
    env.cli("register", "--resume", "now", "--idle-ttl", "120", "--max-catchup", "60",
            "--on-manual-reply", "ignore", cwd=tmp_path)
    keys = ("resume_policy", "idle_ttl", "max_catchup")

    def stored():
        row = env.db().execute("SELECT * FROM agents WHERE name='flag-agent'").fetchone()
        return [row[k] for k in (*keys, "on_manual_reply")]

    env.cli("register", cwd=tmp_path)
    assert stored() == ["now", 120, 60, "ignore"]
    env.cli("register", "--idle-ttl", "300", cwd=tmp_path)
    assert stored() == ["now", 300, 60, "ignore"]
    env.cli("register", cwd=tmp_path)
    assert stored() == ["now", 300, 60, "ignore"]
    # a dispatcher that registers the agent again uses them too
    env.call("deregister", name="flag-agent")
    from doorbell import cli, config, runner
    old, config.ENDPOINT = config.ENDPOINT, env.endpoint
    try:
        runner.ensure_registered("flag-agent", str(tmp_path))
    finally:
        config.ENDPOINT = old
    assert stored() == ["now", 300, 60, "ignore"]


@pytest.mark.skipif(os.name == "nt", reason="making links needs rights on Windows")
def test_register_flags_are_not_saved_through_a_link(env, tmp_path):
    agent = tmp_path / "agent"
    agent.mkdir()
    (agent / ".doorbell-agent").write_text("link-flags\n")
    (agent / "register.yaml").symlink_to(tmp_path / "outside")
    res = json.loads(env.cli("register", "--idle-ttl", "60", cwd=agent).stdout)
    assert "not saved" in res["warning"] and not (tmp_path / "outside").exists()


def test_register_rejects_a_bad_saved_option(env, tmp_path):
    (tmp_path / ".doorbell-agent").write_text("bad-flags\n")
    (tmp_path / "register.yaml").write_text("on_manual_reply: maybe\n")
    r = env.cli("register", cwd=tmp_path, check=False)
    assert r.returncode != 0 and "defer | ignore" in r.stderr
    (tmp_path / "register.yaml").write_text("sub: {}\n")
    r = env.cli("register", cwd=tmp_path, check=False)
    assert r.returncode != 0 and "expected only the keys" in r.stderr


@pytest.mark.skipif(os.name == "nt", reason="Windows stops the process without a signal")
def test_sigterm_stops_the_daemon_cleanly_with_a_waiter_connected(make_env):
    e = make_env()
    e.add_identity()
    name = e.register({"dms": "all"})
    w = e.popen("wait", "--name", name)
    until(lambda: e.agent(name)["waiters"] == 1, what="waiter connected")
    e.proc.terminate()
    assert e.proc.wait(30) == 0
    assert not e.endpoint.exists()
    w.kill()
    w.communicate()


@pytest.mark.parametrize("how", ["observed", "hook"])
def test_an_agents_reply_leaves_a_message_it_has_not_seen_queued(env, alice, how):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "first", user=alice)
    [first] = env.wait_items(name, claim=True)
    env.mock.post(dm, "also cancel the release", user=alice)   # arrives while the agent writes
    until(lambda: len(env.items(name)) == 2, 15, "second item")
    reply = env.mock.post(dm, "answer to the first", user=env.me, app_id="A08SF47R6P4")
    if how == "hook":
        env.call("ack", name=name, by="thread", channel=dm, outcome="replied", note="hook")
    env.settle(dm)
    assert env.mock.count("conversations.history", dm) and reply
    [left] = env.items(name)
    assert texts(left) == ["also cancel the release"] and left["state"] == "pending"
    # Once it has been taken, a reply closes it as before.
    env.items(name, claim=True)
    env.mock.post(dm, "cancelled", user=env.me, app_id="A08SF47R6P4")
    until(lambda: env.items(name) == [], 15, "closed")


@pytest.mark.parametrize("how", ["observed", "hook"])
def test_a_reply_to_a_held_item_leaves_a_newer_message_queued(env, alice, how):
    """`dispatch --ack-on-handoff` holds what it handed over, so the agent's older item is held."""
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "first", user=alice)
    [first] = env.wait_items(name, claim=True)
    env.call("ack", name=name, seqs=[first["seq"]], outcome="held")
    env.mock.post(dm, "also cancel the release", user=alice)
    [second] = env.wait_items(name)
    if how == "hook":
        env.call("ack", name=name, by="thread", channel=dm, outcome="replied", note="hook")
    else:
        env.mock.post(dm, "answer to the first", user=env.me, app_id="A08SF47R6P4")
        until(lambda: "held" not in env.agent(name)["items"], 15, "the held item closed")
    [left] = env.items(name)
    assert left["seq"] == second["seq"] and left["state"] == "pending"
    assert "held" not in env.agent(name)["items"]


def test_an_inactive_agent_with_held_items_is_kept(make_env):
    env = make_env(config={"purge_after": 1})
    env.add_identity()
    alice = env.mock.add_user("alice")
    dm = env.mock.add_dm(alice)
    keeper = env.register({"dms": "all"}, name="keeper", idle_ttl=1)
    until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                   (dm,)).fetchone(), 15, "first read")
    env.mock.post(dm, "for the owner", user=alice)
    [item] = env.wait_items(keeper)
    env.call("ack", name=keeper, seqs=[item["seq"]], outcome="held")
    env.register({"dms": "none"}, name="empty", idle_ttl=1)
    until(lambda: env.agent("empty") is None, 20, "the agent without such items is purged")
    until(lambda: "kept because item(s)" in (env.home / "daemon.log").read_text(), 20, "owner told")
    time.sleep(1)   # several more lifecycle ticks
    assert env.agent(keeper)["items"] == {"held": 1}
    assert (env.home / "daemon.log").read_text().count("kept because item(s)") == 1
    env.call("deregister", name=keeper)


def test_an_agent_kept_past_purge_after_loses_its_send_grant(monkeypatch, tmp_path):
    from doorbell import config
    from doorbell.daemon import Daemon
    for k, f in (("HOME", ""), ("DB", "doorbell.db"), ("CONFIG_FILE", "config.yaml")):
        monkeypatch.setattr(config, k, tmp_path / f)
    (tmp_path / "config.yaml").write_text("notify: false\n")
    d = Daemon()
    long_ago = time.time() - 8 * 86400
    d.db.execute("INSERT INTO agents(id, name, identity, status, inactive_since) "
                 "VALUES(1, 'a', 'U012ABCDEF', 'inactive', ?)", (long_ago,))
    d.db.execute("INSERT INTO items(agent_id, channel, thread_key, state) VALUES(1, 'D1', 'main', 'held')")
    d.db.execute("INSERT INTO grants VALUES('U012ABCDEF', 'a', 'mac', ?)", (long_ago,))
    d.lifecycle()
    assert d.q1("SELECT 1 FROM agents") and d.q1("SELECT 1 FROM items")
    assert not d.q1("SELECT 1 FROM grants")




def test_a_requeued_item_of_a_kept_agent_is_not_purged(monkeypatch, tmp_path):
    import asyncio
    from doorbell import config, server
    from doorbell.daemon import Daemon
    for k, f in (("HOME", ""), ("DB", "doorbell.db"), ("CONFIG_FILE", "config.yaml")):
        monkeypatch.setattr(config, k, tmp_path / f)
    (tmp_path / "config.yaml").write_text("notify: false\n")
    d = Daemon()
    d.db.execute("INSERT INTO agents(id, name, identity, status, inactive_since) "
                 "VALUES(1, 'a', 'U012ABCDEF', 'inactive', ?)", (time.time() - 8 * 86400,))
    d.db.execute("INSERT INTO items(agent_id, channel, thread_key, state) VALUES(1, 'D1', 'main', 'stuck')")
    d.lifecycle()
    asyncio.run(server.op_retry(d, {"all": True}))
    d.lifecycle()
    assert d.q1("SELECT state FROM items")["state"] == "pending"
    d.db.execute("UPDATE agents SET inactive_since=?", (time.time() - 8 * 86400,))   # nobody came for it
    d.lifecycle()
    assert not d.q1("SELECT 1 FROM agents")


@pytest.fixture
def box(monkeypatch, tmp_path):
    """A daemon in this process with one agent and one DM; messages are handed to it by hand."""
    import asyncio
    from types import SimpleNamespace
    from doorbell import config, server
    from doorbell.daemon import Daemon
    for k, f in (("HOME", ""), ("DB", "doorbell.db"), ("CONFIG_FILE", "config.yaml")):
        monkeypatch.setattr(config, k, tmp_path / f)
    (tmp_path / "config.yaml").write_text("notify: false\n")
    d, me, now = Daemon(), "U012ABCDEF", time.time()
    d.db.execute("INSERT INTO conv(identity, channel, kind, other_user, cursor) VALUES(?, 'D1', 'im', 'U2', '0')", (me,))
    d.db.execute("INSERT INTO agents(id, name, identity, status, sub_json, on_manual_reply, floor_ts, last_seen, "
                 "idle_ttl) VALUES(1, 'a', ?, 'detached', '{\"dms\": \"all\"}', 'defer', '0', ?, 1e6)", (me, now))

    def message(at, text, **kw):
        asyncio.run(d.ingest(me, "D1", {"ts": f"{now - 60 + at:.6f}", "text": text, "user": "U2", **kw}))
    return SimpleNamespace(
        d=d, message=message, reply=lambda at: message(at, "answer", user=me, app_id="A08SF47R6P4"),
        op=lambda op, **kw: asyncio.run(server.OPS[op](d, kw)),
        claim=lambda: d.db.execute("UPDATE items SET state='claimed', attempts=attempts+1 WHERE state='pending'"),
        set=lambda seq, state: d.db.execute("UPDATE items SET state=? WHERE seq=?", (state, seq)),
        state=lambda seq: d.q1("SELECT state FROM items WHERE seq=?", seq)["state"])


def test_a_reply_the_hook_acked_leaves_a_message_read_only_now_queued(box):
    box.message(0, "first")
    box.claim()
    box.op("ack", name="a", by="thread", channel="D1", outcome="replied")   # the hook, before the next read
    box.message(58, "also cancel the release")
    box.reply(59)
    assert box.state(1) == "done" and box.state(2) == "pending"


def test_a_late_reply_leaves_a_requeued_item_with_an_unseen_message_queued(box):
    box.message(0, "first")
    box.claim()
    box.set(1, "stuck")
    box.message(10, "never seen")
    assert box.op("retry", seqs=[1])["merged"] == [2]
    box.reply(20)   # the slow agent answers "first" after all
    assert box.state(1) == "pending"
    # Taken, stuck and requeued once more: now everything in it was seen.
    box.claim()
    box.set(1, "stuck")
    box.op("retry", seqs=[1])
    box.reply(30)
    assert box.state(1) == "done"


def test_a_reply_closes_a_requeued_item_whose_messages_were_all_seen(box):
    box.message(0, "first")
    box.claim()
    box.set(1, "stuck")
    box.message(10, "second")
    box.claim()
    box.set(2, "pending")   # its lease ran out
    assert box.op("retry", seqs=[1])["merged"] == [2]
    box.reply(20)
    assert box.state(1) == "done"   # else the agent answers both again
