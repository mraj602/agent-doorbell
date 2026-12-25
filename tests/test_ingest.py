"""Storing a message and queueing it is one step (in-process: the point of failure is inside)."""
import asyncio
import time

import pytest

from conftest import clock_past
from doorbell import config, detect, server
from doorbell.daemon import Daemon
from doorbell.slackapi import RateLimited, SlackError
from mock_slack import REQUIRED_SCOPES, MockSlack


@pytest.fixture
def daemon(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "DB", tmp_path / "doorbell.db")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.yaml")
    d = Daemon()
    d.db.execute("INSERT INTO conv(identity, channel, kind, other_user) VALUES('U012ABCDEF', 'D1', 'im', 'U2')")
    d.db.execute("INSERT INTO agents(name, identity, sub_json, status, floor_ts) "
                 "VALUES('a', 'U012ABCDEF', '{\"dms\": \"all\"}', 'detached', '0')")
    return d


MESSAGE = {"ts": "1700000000.000001", "user": "U2", "text": "hello"}


@pytest.mark.parametrize("where", ["view", "deliver"])
def test_an_interrupted_message_is_delivered_when_read_again(daemon, monkeypatch, where):
    def fail(*a):
        raise OSError("cut off here")
    with monkeypatch.context() as m:
        m.setattr(daemon, where, fail)
        with pytest.raises(OSError):
            asyncio.run(daemon.ingest("U012ABCDEF", "D1", dict(MESSAGE)))
    asyncio.run(daemon.ingest("U012ABCDEF", "D1", dict(MESSAGE)))
    assert daemon.q1("SELECT count(*) n FROM items WHERE state='pending'")["n"] == 1
    assert daemon.q1("SELECT count(*) n FROM item_msgs")["n"] == 1


def test_threads_are_all_read_under_a_low_rate_limit(daemon, monkeypatch):
    """Slack allows one conversations.replies call per pass: every pass must get one thread further."""
    parents = [{"ts": f"170000000{i}.000001", "user": "U2", "text": "p", "latest_reply": f"170000010{i}.000001"}
               for i in range(3)]
    calls = []

    async def api(identity, method, **p):
        if method == "conversations.history":
            return {"messages": [dict(m) for m in reversed(parents)]}
        calls.append(p["ts"])
        if len(calls) % 2 == 0:
            raise RateLimited(1)
        n = p["ts"][9]
        return {"messages": [{"ts": f"170000010{n}.000001", "thread_ts": p["ts"], "user": "U2", "text": f"r{n}"}]}
    monkeypatch.setattr(daemon, "api", api)
    daemon.db.execute("UPDATE conv SET cursor='1600000000.000001'")
    for _ in range(4):
        try:
            asyncio.run(daemon.poll_conv("U012ABCDEF", "D1"))
            break
        except RateLimited:
            pass
    got = {r["text"] for r in daemon.q("SELECT text FROM messages WHERE thread_ts IS NOT NULL")}
    assert got == {"r0", "r1", "r2"} and len(calls) == 5
    assert daemon.q1("SELECT count(*) n FROM items")["n"] == 4   # the DM itself and three threads


def test_one_unreadable_thread_does_not_stop_its_conversation(daemon, monkeypatch):
    good, bad = "1700000001.000001", "1700000002.000001"

    async def api(identity, method, **p):
        if method == "conversations.history":
            return {"messages": [{"ts": ts, "user": "U2", "text": "p", "latest_reply": "1700000100.000001"}
                                 for ts in (bad, good)]}
        if p["ts"] == bad:
            raise SlackError(method, "thread_not_found")
        return {"messages": [{"ts": "1700000100.000001", "thread_ts": good, "user": "U2", "text": "reply"}]}
    monkeypatch.setattr(daemon, "api", api)
    daemon.modes["U012ABCDEF"] = ("search", "")
    daemon.db.execute("UPDATE conv SET cursor='1600000000.000001'")
    asyncio.run(daemon.poll_conv("U012ABCDEF", "D1"))
    assert daemon.q1("SELECT 1 FROM messages WHERE text='reply'")
    assert daemon.q1("SELECT cursor FROM conv")["cursor"] == bad
    marks = {r["parent_ts"]: r["watermark"] for r in daemon.q("SELECT parent_ts, watermark FROM thread_watch")}
    assert marks == {good: "1700000100.000001", bad: bad}
    again = daemon.q1("SELECT next_poll, hot_until FROM thread_watch WHERE parent_ts=?", bad)
    assert time.time() < again["next_poll"] < again["hot_until"] < time.time() + 3600   # it is tried again


def test_threads_of_a_backlog_past_the_first_page_are_read(daemon, monkeypatch):
    top = [{"ts": f"17000000{i:02d}.000001", "user": "U2", "text": f"m{i}"} for i in range(9, -1, -1)]
    top[-1]["latest_reply"] = "1700000100.000001"   # the oldest message: not on the first page

    async def api(identity, method, **p):
        if method == "conversations.replies":
            return {"messages": [{"ts": "1700000100.000001", "thread_ts": p["ts"], "user": "U2", "text": "reply"}]}
        return {"messages": [dict(m) for m in (top if p.get("oldest") else top[:3])], "has_more": not p.get("oldest")}
    monkeypatch.setattr(daemon, "api", api)
    daemon.db.execute("UPDATE conv SET cursor='1600000000.000001'")
    asyncio.run(daemon.poll_conv("U012ABCDEF", "D1"))
    assert daemon.q1("SELECT 1 FROM messages WHERE text='reply'")


@pytest.fixture
def slack(monkeypatch, tmp_path):
    """A daemon whose reads are made by the test, one `poll_once` at a time, against the mock."""
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "DB", tmp_path / "doorbell.db")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.yaml")
    d, mock = Daemon(), MockSlack().start()
    d.cfg.update(slack_api_base=mock.url, notify=False, rate_per_min=60000, pool_history=1e6, cadence_hot=0,
                 cadence_warm=0, thread_watch_every=0)
    (tmp_path / "token").write_text("xoxp-1111-2222-mocktoken\n")
    (tmp_path / "token").chmod(0o600)
    asyncio.run(server.op_identity_add(d, {"token_file": str(tmp_path / "token")}))
    yield d, mock
    mock.stop()


def queued(d):
    return [r["text"] for r in d.q("SELECT m.text FROM deliveries JOIN messages m USING(channel, ts) ORDER BY ts")]


def register(d, name="a", **sub):
    res = asyncio.run(server.op_register(d, {"name": name, "sub": {"dms": "none", **sub}}))
    clock_past(res["agent"]["floor_ts"])


@pytest.mark.parametrize("scopes", [REQUIRED_SCOPES, REQUIRED_SCOPES + ["search:read"]])
@pytest.mark.parametrize("sub", ["channel", "dms"])
def test_messages_between_registering_and_the_first_read_are_delivered(slack, sub, scopes):
    d, mock = slack
    mock.scopes, d.cfg["detect"] = scopes, "auto" if scopes == REQUIRED_SCOPES else "search"
    u = mock.add_user("u")
    ch = mock.add_channel("c") if sub == "channel" else mock.add_dm(u)
    clock_past(mock.post(ch, "before the agent", user=u))
    register(d, **({"everyone_in": [ch]} if sub == "channel" else {"dms": "all"}))
    mock.post(ch, "one", user=u)
    mock.post(ch, "two", user=u)
    asyncio.run(d.poll_once())
    assert queued(d) == ["one", "two"]


@pytest.mark.parametrize("sub", ["channel", "dms"])
def test_a_stop_before_the_first_read_loses_nothing_in_search_mode(slack, sub):
    d, mock = slack
    mock.scopes = REQUIRED_SCOPES + ["search:read"]
    d.cfg.update(detect="search", sweep_overlap=0.05)
    u = mock.add_user("u")
    ch = mock.add_channel("c") if sub == "channel" else mock.add_dm(u)
    register(d, **({"everyone_in": [ch]} if sub == "channel" else {"dms": "all"}))
    mock.post(ch, "early", user=u)
    time.sleep(0.2)   # not running for longer than a sweep looks back
    asyncio.run(d.poll_once())
    assert queued(d) == ["early"]


def test_a_message_sent_while_the_first_read_is_under_way_is_delivered(slack, monkeypatch):
    d, mock = slack
    u, ch, api = mock.add_user("u"), mock.add_channel("c"), d.api
    register(d, everyone_in=[ch])

    async def slow(identity, method, **p):
        r = await api(identity, method, **p)
        if method == "conversations.history" and not mock.channels[ch]["messages"]:
            clock_past(mock.post(ch, "meanwhile", user=u))
        return r
    monkeypatch.setattr(d, "api", slow)
    for _ in range(2):
        asyncio.run(d.poll_once())
    assert queued(d) == ["meanwhile"]


def test_a_stop_between_a_sweep_and_its_reads_loses_nothing(slack, monkeypatch):
    d, mock = slack
    mock.scopes = REQUIRED_SCOPES + ["search:read"]
    d.cfg.update(detect="search", sweep_overlap=0.05, hot_for=0.05)
    u, ch, api = mock.add_user("u"), mock.add_channel("c"), d.api
    register(d, everyone_in=[ch])
    asyncio.run(d.poll_once())
    mock.post(ch, "found, not read", user=u)
    time.sleep(0.1)

    async def cut_off(identity, method, **p):
        if method == "conversations.history":
            raise RateLimited(1)
        return await api(identity, method, **p)
    monkeypatch.setattr(d, "api", cut_off)
    d.next_sweep.clear()
    with pytest.raises(RateLimited):
        asyncio.run(d.poll_once())
    time.sleep(0.2)   # not running for longer than a sweep looks back
    again = Daemon()
    again.cfg.update(d.cfg)
    asyncio.run(again.poll_once())
    assert queued(again) == ["found, not read"]


def test_a_thread_catch_up_is_done_however_long_the_conversations_take(slack):
    d, mock = slack
    mock.scopes = REQUIRED_SCOPES + ["search:read"]
    d.cfg.update(detect="search", history_page=1)
    u, ch = mock.add_user("u"), mock.add_channel("c")
    register(d, channels=[ch])
    asyncio.run(d.poll_once())
    parent = mock.post(ch, "my question", user=mock.me)
    mock.post(ch, "later message", user=u)
    d.next_sweep.clear()
    asyncio.run(d.poll_once())
    mock.post(ch, "answer", user=u, thread_ts=parent)
    detect.read_all_from_cursors(d, mock.me, "test")
    d.db.execute("UPDATE thread_watch SET hot_until=?", (time.time() - 1,))   # the conversations took that long
    asyncio.run(d.poll_once())
    assert queued(d) == ["answer"]


@pytest.mark.parametrize("how", ["sub", "register"])
def test_a_channel_followed_later_is_read_from_then(slack, how):
    d, mock = slack
    u, first, later = mock.add_user("u"), mock.add_channel("c1"), mock.add_channel("c2")
    register(d, everyone_in=[first])
    asyncio.run(d.poll_once())
    clock_past(mock.post(later, f"<@{mock.me}> before", user=u))
    if how == "sub":
        asyncio.run(server.op_sub(d, {"name": "a", "action": "add", "key": "everyone_in", "values": [later]}))
        clock_past(time.time())
    else:   # another agent; the first one must not get the old mention
        register(d, "b", everyone_in=[later])
    mock.post(later, "after", user=u)
    asyncio.run(d.poll_once())
    assert queued(d) == ["after"]


def test_old_dms_of_someone_who_joins_a_followed_group_are_not_delivered(slack):
    d, mock = slack
    u, v = mock.add_user("u"), mock.add_user("v")
    group, dm = mock.add_usergroup("team", [u]), mock.add_dm(v)
    d.cfg["usergroups_every"] = 0
    register(d, dms="followed", usergroups=[group])
    asyncio.run(d.poll_once())
    clock_past(mock.post(dm, "before joining", user=v))
    mock.usergroups[group]["users"].append(v)
    asyncio.run(d.poll_once())
    mock.post(dm, "after", user=v)
    asyncio.run(d.poll_once())
    assert queued(d) == ["after"]


@pytest.mark.parametrize("how", ["sub", "register"])
def test_a_channel_followed_again_is_read_from_then(slack, how):
    d, mock = slack
    u, kept, ch = mock.add_user("u"), mock.add_channel("c1"), mock.add_channel("c2")

    def follow(action):
        if how == "sub":
            asyncio.run(server.op_sub(d, {"name": "a", "action": action, "key": "everyone_in", "values": [ch]}))
        else:
            register(d, everyone_in=[kept, ch] if action == "add" else [kept])
        clock_past(time.time())
    register(d, everyone_in=[kept, ch])
    parent = mock.post(ch, "parent", user=u)
    mock.post(ch, "reply", user=u, thread_ts=parent)
    asyncio.run(d.poll_once())
    d.db.execute("UPDATE thread_watch SET hot_until=0")
    follow("remove")
    asyncio.run(d.poll_once())
    mock.post(ch, "unfollowed", user=u)
    clock_past(mock.post(ch, "unfollowed reply", user=u, thread_ts=parent))
    follow("add")
    mock.post(ch, "after", user=u)
    mock.post(ch, "reply after", user=u, thread_ts=parent)
    asyncio.run(d.poll_once())
    assert queued(d) == ["parent", "reply", "after", "reply after"]


def test_a_sweep_does_not_deliver_what_was_sent_before_a_channel_was_followed(slack):
    d, mock = slack
    mock.scopes, d.cfg["detect"] = REQUIRED_SCOPES + ["search:read"], "search"
    u, first, later = mock.add_user("u"), mock.add_channel("c1"), mock.add_channel("c2")
    register(d, everyone_in=[first])
    asyncio.run(d.poll_once())
    parent = mock.post(later, "before", user=u)
    mock.post(later, "reply before", user=u, thread_ts=parent)
    clock_past(mock.post(later, f"<@{mock.me}>", user=u))   # a mention comes from any conversation
    asyncio.run(server.op_sub(d, {"name": "a", "action": "add", "key": "everyone_in", "values": [later]}))
    clock_past(time.time())
    mock.post(later, "after", user=u)
    mock.post(later, "reply after", user=u, thread_ts=parent)
    for _ in range(3):
        d.next_sweep.clear()
        asyncio.run(d.poll_once())
    assert queued(d) == [f"<@{mock.me}>", "after", "reply after"]


def test_registering_again_keeps_the_place_and_an_inactive_agents_catch_up(slack):
    d, mock = slack
    u, ch = mock.add_user("u"), mock.add_channel("c")
    register(d, everyone_in=[ch])
    asyncio.run(d.poll_once())
    mock.post(ch, "one", user=u)
    register(d, everyone_in=[ch])   # what an agent does at every start
    asyncio.run(d.poll_once())
    d.db.execute("UPDATE agents SET status='inactive'")
    asyncio.run(d.poll_once())
    clock_past(mock.post(ch, "two", user=u))
    register(d, "b", everyone_in=[ch])
    register(d, everyone_in=[ch])
    asyncio.run(d.poll_once())
    assert queued(d) == ["one", "two"]


def test_registering_works_while_another_agents_user_group_cannot_be_read(slack):
    d, mock = slack
    group = mock.add_usergroup("team", [mock.add_user("u")])
    register(d, usergroups=[group])
    d.last_usergroups.clear()
    mock.errors["usergroups.list"] = "internal_error"
    register(d, "b", dms="all")
    assert d.q1("SELECT 1 FROM agents WHERE name='b'")


def test_an_agent_registered_while_locked_misses_nothing_when_another_one_follows(slack):
    d, mock = slack
    u, ch = mock.add_user("u"), mock.add_channel("c")
    register(d, "a", everyone_in=[ch])
    clock_past(mock.post(ch, "for a", user=u))   # nothing is read yet
    register(d, "b", everyone_in=[ch])
    asyncio.run(d.poll_once())
    assert queued(d) == ["for a"]


def test_a_reply_sent_between_the_window_and_the_backlog_read_is_delivered(slack, monkeypatch):
    d, mock = slack
    u, ch, api, sent = mock.add_user("u"), mock.add_channel("c"), d.api, []
    d.cfg["history_page"] = 2
    register(d, everyone_in=[ch])
    asyncio.run(d.poll_once())
    parent = [mock.post(ch, f"m{i}", user=u) for i in range(4)][-1]

    async def busy(identity, method, **p):
        if method == "conversations.history" and p.get("oldest") and not sent:   # the backlog read
            sent.append(clock_past(mock.post(ch, "reply", user=u, thread_ts=parent)))
            mock.post(ch, "next", user=u)
        return await api(identity, method, **p)
    monkeypatch.setattr(d, "api", busy)
    for _ in range(3):
        asyncio.run(d.poll_once())
    assert sent and queued(d) == ["m0", "m1", "m2", "m3", "reply", "next"]


def test_a_reply_missed_by_a_short_window_is_delivered_when_its_thread_shows_again(slack):
    d, mock = slack
    u, ch = mock.add_user("u"), mock.add_channel("c")
    register(d, channels=[ch], users=[u])
    asyncio.run(d.poll_once())
    parent = mock.post(ch, "my question", user=mock.me)
    asyncio.run(d.poll_once())
    d.db.execute("UPDATE thread_watch SET next_poll=?", (time.time() + 3600,))   # its own turn is far off
    mock.post(ch, "answer", user=u, thread_ts=parent)
    mock.post(ch, "next", user=u)
    mock.max_page = 1   # Slack may return fewer messages than asked for
    asyncio.run(d.poll_once())
    mock.max_page = None
    asyncio.run(d.poll_once())
    assert queued(d) == ["answer", "next"]


def test_joining_an_older_thread_does_not_deliver_its_earlier_replies(slack):
    """Socket Mode tells of the owner's reply before the thread was ever read."""
    d, mock = slack
    u, first, later = mock.add_user("u"), mock.add_channel("c1"), mock.add_channel("c2")
    register(d, channels=[first])
    asyncio.run(d.poll_once())
    parent = mock.post(later, "parent", user=u)
    clock_past(mock.post(later, "reply before", user=u, thread_ts=parent))
    asyncio.run(server.op_sub(d, {"name": "a", "action": "add", "key": "channels", "values": [later]}))
    clock_past(time.time())
    d.chans[mock.me].add(later)
    mine = mock.post(later, "my reply", user=mock.me, thread_ts=parent)
    asyncio.run(d.on_event(mock.me, {"channel": later, "ts": mine, "thread_ts": parent, "user": mock.me, "text": "my reply"}))
    mock.post(later, "reply after", user=u, thread_ts=parent)
    asyncio.run(d.poll_conv(mock.me, later))
    assert queued(d) == ["reply after"]
