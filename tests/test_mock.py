"""The fake Slack itself."""
import time

from mock_slack import MockSlack


def test_every_message_gets_its_own_timestamp(monkeypatch):
    mock = MockSlack()
    ch = mock.add_channel("c")
    monkeypatch.setattr(time, "time", lambda: 1700000000.123)   # many posts within one clock tick
    ts = [mock.post(ch, "x", user="U012ABCDEF") for _ in range(1000)]
    assert len(set(ts)) == 1000 and ts == sorted(ts)
