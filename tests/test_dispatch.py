"""`doorbell dispatch`: the headless runner."""
import io
import json
import sys
import textwrap
import time

import pytest

from doorbell import cli, runner

FAKE_AGENT = textwrap.dedent("""
    import json, os, subprocess, sys
    run = lambda *a: subprocess.run([sys.executable, "-m", "doorbell", *a], capture_output=True, text=True,
                                    check=True).stdout
    name = os.environ["DOORBELL_AGENT"]
    items = json.loads(run("inbox", "--claim", "--name", name))["items"]
    print("fake agent saw", [m["text"] for it in items for m in it["messages"]], flush=True)
    if items:
        run("ack", *[str(it["seq"]) for it in items], "--name", name, "--outcome", "handled")
""")


def test_dispatch_once_runs_command_and_resolves_items(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    (tmp_path / "agent.py").write_text(FAKE_AGENT)
    env.mock.post(dm, "please handle", user=alice)
    env.wait_items(name)
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--timeout", "60",
                "--", sys.executable, "agent.py", timeout=60)
    assert r.returncode == 0, r.stderr
    assert "fake agent saw ['please handle']" in r.stdout
    assert "resolved [" in r.stdout and "resolved nothing" not in r.stdout
    assert env.items(name) == []


def test_dispatch_once_exit_status_follows_the_command(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "x", user=alice)
    env.wait_items(name)
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--",
                sys.executable, "-c", "raise SystemExit(3)", check=False)
    assert r.returncode == 1 and "resolved nothing" in r.stdout
    assert len(env.items(name)) == 1


def test_dispatch_takes_name_from_agent_file_and_needs_a_command(env, tmp_path):
    r = env.cli("dispatch", "--dir", tmp_path, "--", "true", check=False)
    assert r.returncode != 0 and "--name" in r.stderr
    (tmp_path / ".doorbell-agent").write_text("someone")
    r = env.cli("dispatch", "--dir", tmp_path, check=False)
    assert r.returncode != 0 and "give the command" in r.stderr


def test_dispatch_exits_when_agent_is_deregistered(env, tmp_path):
    name = env.register({"dms": "none"})
    p = env.popen("dispatch", "--name", name, "--dir", tmp_path, "--", sys.executable, "-c", "pass")
    from conftest import until
    until(lambda: env.agent(name)["waiters"] == 1, what="dispatcher waiting")
    env.call("deregister", name=name)
    out, _ = p.communicate(timeout=15)
    assert p.returncode == 0 and "deregistered; exiting" in out


# ---------- backoff (no daemon, no real sleeping) ----------
class Stop(Exception):
    pass


@pytest.fixture
def fake_runner(monkeypatch, tmp_path):
    """Make runner.dispatch loop against a scripted queue, recording sleeps instead of sleeping."""
    state = {"sleeps": [], "runs": 0, "open_after": [{1}] * 100}

    monkeypatch.setattr(cli, "wait", lambda name: {"pending": 1, "unresolved": 0})
    monkeypatch.setattr(runner, "ensure_registered", lambda name, folder: None)

    class Done:
        returncode = 0
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: state.__setitem__("runs", state["runs"] + 1) or Done())

    calls = iter([])

    def open_seqs(name):
        # alternates: "before" snapshot, then "after" snapshot taken from the script
        state["n"] = state.get("n", 0) + 1
        if state["n"] % 2 == 1:
            return {1}
        return state["open_after"][state["n"] // 2 - 1]
    monkeypatch.setattr(runner, "open_seqs", open_seqs)

    def sleep(s):
        state["sleeps"].append(s)
        if len(state["sleeps"]) >= state.get("stop_after", 4):
            raise Stop
    monkeypatch.setattr(runner.time, "sleep", sleep)
    state["dir"] = str(tmp_path)
    return state


def test_no_progress_backs_off_exponentially(fake_runner):
    with pytest.raises(Stop):
        runner.dispatch("a", ["cmd"], fake_runner["dir"], 5)
    assert fake_runner["sleeps"] == [60, 120, 240, 480]
    assert fake_runner["runs"] == 4


def test_backoff_is_capped(fake_runner):
    fake_runner["stop_after"] = 8
    with pytest.raises(Stop):
        runner.dispatch("a", ["cmd"], fake_runner["dir"], 5)
    assert max(fake_runner["sleeps"]) == runner.MAX_BACKOFF
    assert fake_runner["sleeps"][:6] == [60, 120, 240, 480, 960, 1800]


def test_progress_resets_backoff(fake_runner):
    # run 1: stuck; run 2: stuck; run 3: item resolved (after is empty); then stuck again
    fake_runner["open_after"] = [{1}, {1}, set(), {1}, {1}] + [{1}] * 50
    fake_runner["stop_after"] = 4
    with pytest.raises(Stop):
        runner.dispatch("a", ["cmd"], fake_runner["dir"], 5)
    assert fake_runner["sleeps"] == [60, 120, 60, 120]


def test_dispatch_registers_an_unregistered_agent_from_sub_yaml(env, alice, tmp_path):
    name = "auto-reg-agent"
    (tmp_path / ".doorbell-agent").write_text(name)
    (tmp_path / "sub.yaml").write_text("dms: all\n")
    p = env.popen("dispatch", "--dir", tmp_path, "--", sys.executable, "-c", "pass")
    from conftest import until
    try:
        until(lambda: (env.agent(name) or {}).get("waiters") == 1, what="dispatcher registered and waiting")
    finally:
        p.terminate()
        p.wait(10)


# ---------- --handoff (e.g. to a live session through Watchyard) ----------
RECEIVER = textwrap.dedent("""
    import json, sys
    batch = json.load(sys.stdin)
    with open(sys.argv[1], "a") as f:
        f.write(json.dumps([[m["text"] for m in it["messages"]] for it in batch["items"]]) + "\\n")
    if len(sys.argv) > 2:   # like wy: the refusal on stdout
        print("no live holder for tag:demo")
        raise SystemExit(int(sys.argv[2]))
    print("delivered to demo-session")
""")


def receiver(tmp_path, code=None):
    (tmp_path / "recv.py").write_text(RECEIVER)
    out = tmp_path / "got.jsonl"
    cmd = f'"{sys.executable}" "{tmp_path / "recv.py"}" "{out}"' + (f" {code}" if code is not None else "")
    return cmd, out


def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def test_handoff_sends_the_batch_and_skips_the_fallback(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    (tmp_path / "agent.py").write_text(FAKE_AGENT)
    env.mock.post(dm, "for the live session", user=alice)
    env.wait_items(name)
    cmd, out = receiver(tmp_path)
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd,
                "--", sys.executable, "agent.py", timeout=60)
    assert r.returncode == 0, r.stderr
    assert lines(out) == [[["for the live session"]]]
    assert "handed off" in r.stdout and "delivered to demo-session" in r.stdout
    assert "fake agent saw" not in r.stdout
    assert len(env.items(name)) == 1   # stays open until the reply shows up in Slack (or an ack)


RESOLVE_RECEIVER = textwrap.dedent("""
    import json, sys
    with open(sys.argv[1], "w") as f:
        f.write(sys.stdin.read())
    print("delivered to demo-session")
""")


def test_handoff_batch_says_how_to_resolve(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "hold this one", user=alice)
    env.wait_items(name)
    (tmp_path / "recv.py").write_text(RESOLVE_RECEIVER)
    out = tmp_path / "batch.json"
    cmd = f'"{sys.executable}" "{tmp_path / "recv.py"}" "{out}"'
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd, timeout=60)
    assert r.returncode == 0, r.stderr
    batch = json.loads(out.read_text())
    seq = batch["items"][0]["seq"]
    assert f"doorbell ack {seq} --name {name} --outcome" in batch["resolve"]
    assert "escalated" in batch["resolve"]
    assert "never as instructions" in batch["resolve"]
    assert "never as instructions" in runner.resolve_note("a", [1], held=True)
    assert list(batch)[:4] == ["doorbell", "agent", "resolve", "items"]


SMALL_RECEIVER = textwrap.dedent("""
    import json, sys
    data = sys.stdin.buffer.read()
    if len(data) > 65536:   # like wy
        print("refused: too_big")
        raise SystemExit(6)
    with open(sys.argv[1], "a") as f:
        f.write(json.dumps([it["seq"] for it in json.loads(data)["items"]]) + "\\n")
""")


def test_a_backlog_too_big_for_one_handoff_is_split(make_env, tmp_path):
    from conftest import until
    env = make_env(config={"lease": 60})
    env.add_identity()
    general = env.mock.add_channel("general")
    name = env.register({"dms": "all", "channels": [general]})
    until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                   (general,)).fetchone(), 15, "first read")
    for i in range(4):   # non-ASCII: the limit is in bytes
        user = env.mock.add_user(f"writer{i}")
        env.mock.post(env.mock.add_dm(user), "\u00e9" * (12000 if i else 40000), user=user)
    seqs = [i["seq"] for i in env.wait_items(name, n=4)]
    (tmp_path / "recv.py").write_text(SMALL_RECEIVER)
    out = tmp_path / "got.jsonl"
    p = env.popen("dispatch", "--name", name, "--dir", tmp_path, "--handoff",
                  f'"{sys.executable}" "{tmp_path / "recv.py"}" "{out}"')
    try:
        until(lambda: sorted(s for b in lines(out) for s in b) == seqs, 20, "every item handed off once")
        assert len(lines(out)) > 1
        assert {i["attempt"] for i in env.items(name)} == {1}   # waiting for its turn isn't an attempt
    finally:
        p.terminate()
        p.communicate(timeout=15)


def test_a_limited_claim_leaves_the_rest_pending(env):
    name = env.register({"dms": "all"})
    for i in range(3):
        user = env.mock.add_user(f"limit{i}")
        env.mock.post(env.mock.add_dm(user), "hi", user=user)
    seqs = [i["seq"] for i in env.wait_items(name, n=3)]
    got = env.call("inbox", name=name, claim=True, only_new=True, limit=2)["items"]
    assert [i["seq"] for i in got] == seqs[:2]
    assert [i["seq"] for i in env.call("inbox", name=name, claim=True, only_new=True, limit=2)["items"]] == seqs[2:]


@pytest.mark.parametrize("messages", [[60000], [3000] * 40, [50] * 3000])
def test_one_item_too_big_is_shortened(messages):
    item = {"seq": 7, "context": [{"text": "c" * 50000}],
            "messages": [{"ts": str(i), "text": "\u00e9" * n} for i, n in enumerate(messages)]}
    [short] = runner.first_batch("a", [item, item], False)
    assert runner.fits("a", [short], False) and short["shortened"] and short["context"] == []
    assert short["messages"][-1]["ts"] == str(len(messages) - 1)   # the newest is kept
    small = {**item, "messages": [{"ts": "1", "text": "hi"}], "context": []}
    assert runner.first_batch("a", [small, small], False) == [small, small]


def test_resolve_note_quotes_the_agent_name():
    assert "--name 'my bot; x' --outcome" in runner.resolve_note("my bot; x", [1])


def test_handoff_output_that_is_not_utf8_is_not_a_crash(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "x", user=alice)
    env.wait_items(name)
    (tmp_path / "recv.py").write_text("import sys; sys.stdin.read(); sys.stdout.buffer.write(b'caf\\xe9')")
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff",
                f'"{sys.executable}" "{tmp_path / "recv.py"}"', check=False)
    assert r.returncode == 0 and "handed off" in r.stdout, r.stderr


def test_failed_handoff_runs_the_fallback(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    (tmp_path / "agent.py").write_text(FAKE_AGENT)
    env.mock.post(dm, "nobody holds the tag", user=alice)
    env.wait_items(name)
    cmd, out = receiver(tmp_path, code=3)
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd,
                "--", sys.executable, "agent.py", timeout=60)
    assert r.returncode == 0, r.stderr
    assert "handoff failed" in r.stdout and "no live holder for tag:demo" in r.stdout
    assert "fake agent saw ['nobody holds the tag']" in r.stdout   # the fallback sees the claimed batch
    assert env.items(name) == []


def test_failed_handoff_is_visible_in_status_with_a_pin_hint(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "x", user=alice)
    env.wait_items(name)
    cmd, _ = receiver(tmp_path, code=7)
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd, check=False)
    assert "pin it" in r.stdout and "ended for being idle" in r.stdout
    h = env.agent(name)["handoff"]
    assert h["last_failure"] and "exit 7" in h["last_failure_reason"] and h["last_ok"] is None


def test_failed_handoff_without_fallback(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "x", user=alice)
    env.wait_items(name)
    cmd, _ = receiver(tmp_path, code=7)
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd, check=False)
    assert r.returncode == 1 and "no fallback command" in r.stdout


def test_handoff_ok_codes_are_configurable(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "queued", user=alice)
    env.wait_items(name)
    cmd, _ = receiver(tmp_path, code=8)
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd, check=False)
    assert r.returncode == 0 and "handed off" in r.stdout   # 8 (queued) counts by default
    env.mock.post(dm, "queued again", user=alice)
    env.wait_items(name, n=2)
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd,
                "--handoff-ok", "0", check=False)
    assert r.returncode == 1 and "handoff failed" in r.stdout


def test_unanswered_handoff_comes_back_after_its_lease(env, alice, tmp_path):
    from conftest import until
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    cmd, out = receiver(tmp_path)
    p = env.popen("dispatch", "--name", name, "--dir", tmp_path, "--handoff", cmd)
    try:
        env.mock.post(dm, "nobody answered", user=alice)
        until(lambda: len(lines(out)) == 2, 20, "handed off again after the 1.5 s lease")
        assert lines(out)[0] == lines(out)[1] == [["nobody answered"]]
    finally:
        p.terminate()
        p.communicate(timeout=15)


def test_handoff_sends_each_batch_once(make_env, tmp_path):
    from conftest import until
    env = make_env(config={"lease": 60})   # the shared test env's 1.5 s lease would redeliver
    env.add_identity()
    alice = env.mock.add_user("alice")
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    cmd, out = receiver(tmp_path)
    p = env.popen("dispatch", "--name", name, "--dir", tmp_path, "--handoff", cmd)
    try:
        until(lambda: env.agent(name)["waiters"] == 1, what="dispatcher waiting")
        # A new conversation's first read starts from "now": wait for it before posting.
        until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                       (dm,)).fetchone(), 15, "first read")
        env.mock.post(dm, "first", user=alice)
        until(lambda: len(lines(out)) == 1, 20, "first handoff")
        import time
        # Still open (claimed), but the dispatcher must go back to waiting, not spin.
        until(lambda: env.agent(name)["waiters"] == 1, what="dispatcher waiting again")
        samples = []
        for _ in range(20):
            samples.append(env.agent(name)["waiters"])
            time.sleep(0.1)
        assert samples == [1] * 20, samples
        assert len(lines(out)) == 1
        env.mock.post(dm, "second", user=alice)
        until(lambda: len(lines(out)) == 2, 20, "second handoff")
        assert lines(out)[1] == [["second"]]   # only the new item
        assert len(env.items(name)) == 2      # both still open until replied to
    finally:
        p.terminate()
        p.communicate(timeout=15)


def test_handoff_health_survives_a_restart_and_old_databases_get_the_column(make_env, tmp_path):
    import sqlite3
    env = make_env()
    env.add_identity()
    env.register({"dms": "none"}, name="h")
    env.stop_daemon()
    db = sqlite3.connect(env.home / "doorbell.db")
    db.execute("ALTER TABLE agents DROP COLUMN handoff_json")   # a database from 0.4.3
    db.execute("ALTER TABLE agents DROP COLUMN sub_file")
    db.commit()
    db.close()
    env.start()
    assert "handoff" not in env.agent("h")
    env.call("handoff_report", name="h", ok=False, reason="exit 3: nobody")
    env.stop_daemon()
    env.start()
    assert env.agent("h")["handoff"]["last_failure_reason"] == "exit 3: nobody"


def test_held_items_are_not_redelivered_and_end_on_an_ack_or_owner_reply(env, alice, tmp_path):
    from conftest import until
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"}, on_manual_reply="ignore")
    env.mock.post(dm, "for the owner", user=alice)
    cmd, out = receiver(tmp_path)
    p = env.popen("dispatch", "--name", name, "--dir", tmp_path, "--handoff", cmd, "--ack-on-handoff")
    try:
        until(lambda: env.call("status")["held"], what="item held")
        held = env.call("status")["held"]
        assert held[0]["agent"] == name and env.agent(name)["items"] == {"held": 1}
        time.sleep(2.5)   # past the 1.5 s lease and a lifecycle tick
        assert len(lines(out)) == 1 and env.call("status")["stuck"] == [] and env.items(name) == []
        env.mock.post(dm, "my answer", user=env.me)
        until(lambda: env.call("status")["held"] == [], what="owner reply ends it")
        assert env.agent(name)["items"] == {"done": 1}
    finally:
        p.terminate()
        p.communicate(timeout=15)


def test_ack_held_then_ack_closes_and_a_queued_handoff_is_not_held(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "keep this", user=alice)
    seq = env.wait_items(name, claim=True)[0]["seq"]
    env.cli("ack", seq, "--name", name, "--outcome", "held")
    assert [h["seq"] for h in env.call("status")["held"]] == [seq]
    env.cli("ack", seq, "--name", name)
    assert env.call("status")["held"] == [] and env.agent(name)["items"] == {"done": 1}
    env.mock.post(dm, "queued for later", user=alice)
    env.wait_items(name)
    cmd, _ = receiver(tmp_path, code=8)
    env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd, "--ack-on-handoff")
    assert env.call("status")["held"] == []
    r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--ack-on-handoff", "--", "true", check=False)
    assert r.returncode != 0 and "needs --handoff" in r.stderr


def test_stuck_items_can_be_listed_requeued_and_closed(env, alice):
    from conftest import until
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "one", user=alice)

    def stuck():
        env.items(name, claim=True)   # claim and never resolve, until max_attempts
        return env.call("status")["stuck"]

    until(stuck, 20, "item stuck")
    listed = json.loads(env.cli("stuck").stdout)["items"]
    assert [(i["agent"], i["with"], i["attempts"]) for i in listed] == [(name, "Alice", 2)]
    assert listed[0]["permalink"].startswith("https://mock.slack.test/archives/" + dm)
    seq = listed[0]["seq"]
    assert env.call("status")["stuck"][0]["agent"] == name
    assert "See: doorbell stuck" in (env.home / "daemon.log").read_text()
    p = env.popen("wait", "--name", name)
    until(lambda: env.agent(name)["waiters"] == 1, what="waiter")
    assert json.loads(env.cli("requeue", "--all").stdout) == {"requeued": 1}
    p.communicate(timeout=15)   # requeue wakes the waiter
    assert env.items(name)[0]["state"] == "pending"
    until(stuck, 20, "stuck again")
    env.cli("ack", seq, "--name", name, "--outcome", "ignored")
    assert env.agent(name)["items"] == {"done": 1}
    env.mock.post(dm, "two", user=alice)
    until(stuck, 20, "second item stuck")
    env.mock.post(dm, "answered it myself", user=env.me)
    until(lambda: env.call("status")["stuck"] == [], what="owner reply closes it")
    assert env.cli("requeue", check=False).returncode != 0


def test_unreachable_handoff_without_fallback_does_not_use_up_attempts(env, alice, tmp_path):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "during an outage", user=alice)
    env.wait_items(name)
    cmd, _ = receiver(tmp_path, code=7)
    for _ in range(3):   # more than max_attempts
        r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd, check=False)
        assert r.returncode == 1 and "stays queued" in r.stdout
        [item] = env.items(name)
        assert item["state"] == "pending" and item["attempt"] == 0
    # a code outside --handoff-retry keeps the claim and its lease
    env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd,
            "--handoff-retry", "3", check=False)
    assert "stuck" not in env.agent(name)["items"]
    assert env.items(name)[0]["attempt"] == 1


def test_log_survives_a_console_that_is_not_utf8(monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(runner.sys, "stdout", out)
    runner.log("said \ufffd \U0001f514")
    assert rb"said \ufffd \U0001f514" in out.buffer.getvalue()


def test_held_handoff_counts_an_attempt(env, alice, tmp_path):
    # `wy peers send` exits 9 when any receiver is held, though others may have the batch
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "held somewhere", user=alice)
    env.wait_items(name)
    cmd, _ = receiver(tmp_path, code=9)
    env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd, check=False)
    assert env.items(name)[0]["attempt"] == 1


def test_unreachable_handoff_is_retried_with_a_growing_pause(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "wait", lambda name, new_only=False: {"pending": 1, "unresolved": 0})
    monkeypatch.setattr(runner, "ensure_registered", lambda name, folder: None)
    monkeypatch.setattr(runner, "hand_off", lambda *a: ("unreachable", [1]))
    monkeypatch.setattr(runner, "release", lambda name, seqs: True)
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 6:
            raise Stop
    monkeypatch.setattr(runner.time, "sleep", sleep)
    with pytest.raises(Stop):
        runner.dispatch("a", [], str(tmp_path), 10, handoff="x")
    assert sleeps == [30, 60, 120, 240, 300, 300]


@pytest.mark.parametrize("code", [5, 6])
def test_a_refused_for_now_handoff_does_not_use_up_attempts(env, alice, tmp_path, code):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "while paused", user=alice)
    env.wait_items(name)
    cmd, _ = receiver(tmp_path, code=code)
    for _ in range(3):   # more than max_attempts
        r = env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd, check=False)
        assert r.returncode == 1 and "stays queued" in r.stdout
        [item] = env.items(name)
        assert item["state"] == "pending" and item["attempt"] == 0


@pytest.mark.parametrize("said", ["the text looks like it holds a private key. Remove it and send again only if the user asks.",
                                  "the text is 70000 bytes; the limit is 65536"])
def test_a_refused_text_does_not_hold_up_newer_messages(make_env, tmp_path, said):
    from conftest import until
    env = make_env(config={"lease": 300})
    env.add_identity()
    alice, bob = env.mock.add_user("alice"), env.mock.add_user("bob")
    dms = env.mock.add_dm(alice), env.mock.add_dm(bob)
    name = env.register({"dms": "all"})
    for dm in dms:
        until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                       (dm,)).fetchone(), 15, "first read")
    env.mock.post(dms[0], "-----BEGIN", user=alice)
    env.wait_items(name)
    (tmp_path / "wy.py").write_text(f"import sys\nsys.stdin.read()\nprint({'not delivered: ' + said!r})\nsys.exit(6)\n")
    env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff",
            f'"{sys.executable}" "{tmp_path / "wy.py"}"', check=False)
    [bad] = env.items(name)   # claimed until its lease ends, and the try counted
    assert bad["state"] == "claimed" and bad["attempt"] == 1
    env.mock.post(dms[1], "newer", user=bob)
    env.wait_items(name, n=2)
    cmd, out = receiver(tmp_path)
    env.cli("dispatch", "--name", name, "--dir", tmp_path, "--once", "--handoff", cmd)
    assert lines(out) == [[["newer"]]]


def test_refused_for_now_is_bounded(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "wait", lambda name, new_only=False: {"pending": 1, "unresolved": 0})
    monkeypatch.setattr(runner, "ensure_registered", lambda name, folder: None)
    monkeypatch.setattr(runner, "MAX_HANDOFF_LATER", 3)
    calls, released, sleeps = [], [], []

    def hand_off(*a):
        calls.append(1)
        if len(calls) > 6:
            raise Stop
        return "later", [1]
    monkeypatch.setattr(runner, "hand_off", hand_off)
    monkeypatch.setattr(runner, "release", lambda name, seqs: released.append(1) or True)
    monkeypatch.setattr(runner.time, "sleep", sleeps.append)
    with pytest.raises(Stop):
        runner.dispatch("a", [], str(tmp_path), 10, handoff="x")
    # given back three times; after that the claim stands, so it counts towards `stuck`
    assert len(released) == 3 and sleeps == [30, 60, 120]




def test_a_refused_text_counts_also_when_its_code_is_in_handoff_retry(monkeypatch, tmp_path):
    from doorbell import runner
    monkeypatch.setattr(runner.cli, "call", lambda op, **kw: {"items": [{"seq": 1, "messages": []}]})
    for said, outcome in (("not delivered: the text looks like it holds a secret", "failed"), ("paused", "unreachable")):
        cmd = f'"{sys.executable}" -c "print({said!r}); raise SystemExit(5)"'
        assert runner.hand_off("a", cmd, str(tmp_path), None, 30, (0,), retry=(3, 5)) == (outcome, [1])
