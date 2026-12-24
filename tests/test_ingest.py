"""Reading threads when Slack limits or refuses some reads (in-process, with a scripted Slack)."""
import asyncio
import time
"""Storing a message and queueing it is one step (in-process: the point of failure is inside)."""
import asyncio

import pytest

from doorbell import config
from doorbell.daemon import Daemon
from doorbell.slackapi import RateLimited, SlackError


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
