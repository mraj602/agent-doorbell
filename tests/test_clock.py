"""A wall clock that is set back (in-process: the clock is replaced)."""
import asyncio
import time

import pytest

from doorbell import config
from doorbell.daemon import Daemon


def test_a_clock_set_back_does_not_put_reads_off(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "DB", tmp_path / "doorbell.db")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.yaml")
    daemon = Daemon()
    real = time.time
    daemon.db.execute("INSERT INTO conv(identity, channel, next_poll) VALUES('U012ABCDEF', 'D1', ?)", (real() + 120,))
    daemon.pause_until["conversations.history"] = real() + 30
    daemon.calls.extend([real()] * 40)
    daemon.check_clock()   # no jump: nothing moves
    assert daemon.q1("SELECT next_poll FROM conv")["next_poll"] > real() + 100
    monkeypatch.setattr(time, "time", lambda: real() - 3600)
    daemon.check_clock()
    assert daemon.q1("SELECT next_poll FROM conv")["next_poll"] <= time.time() + 121
    assert daemon.pause_until["conversations.history"] <= time.time() + 31
    assert max(daemon.calls) <= time.time()


@pytest.mark.parametrize("ahead", [True, False])
def test_messages_after_a_clock_that_was_ahead_is_corrected_are_delivered(monkeypatch, tmp_path, ahead):
    """An agent registered while the clock was an hour ahead. (False: the clock was right and is set
    wrong; Slack's timestamps say so, and what came before the agent registered stays undelivered.)"""
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "DB", tmp_path / "doorbell.db")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.yaml")
    real, wrong, me = time.time, 3600 if ahead else 0, "U012ABCDEF"
    monkeypatch.setattr(time, "time", lambda: real() + wrong)
    d = Daemon()
    slack_now = real()

    def message(at):
        ts = f"{slack_now + at:.6f}"
        asyncio.run(d.ingest(me, "D1", {"ts": ts, "text": "hello", "user": "U2"}))
        return d.q1("SELECT 1 FROM deliveries WHERE ts=?", ts)
    d.db.execute("INSERT INTO conv(identity, channel, kind, other_user) VALUES(?, 'D1', 'im', 'U2')", (me,))
    d.db.execute("INSERT INTO agents(id, name, identity, status, sub_json, floor_ts) "
                 "VALUES(1, 'a', ?, 'detached', '{\"dms\": \"all\"}', ?)", (me, f"{time.time():.6f}"))
    d.follow_from_now(me, ["D1"])
    if not ahead:
        assert message(1)
    monkeypatch.setattr(time, "time", lambda: real() + wrong - 3600)
    d.check_clock()
    if ahead:
        assert float(d.q1("SELECT cursor FROM conv")["cursor"]) <= time.time()
        assert float(d.followed_at[(me, "D1")]) <= time.time()
        assert message(1)
    assert not message(-600)
