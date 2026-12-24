"""A wall clock that is set back (in-process: the clock is replaced)."""
import time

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
