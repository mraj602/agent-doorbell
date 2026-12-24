"""Reading threads when Slack limits or refuses some reads (in-process, with a scripted Slack)."""
import asyncio

import pytest

from doorbell import config
from doorbell.daemon import Daemon
from doorbell.slackapi import RateLimited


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
