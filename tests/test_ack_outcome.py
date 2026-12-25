"""A mistyped outcome must not close an item."""
import pytest


def test_an_unknown_outcome_is_refused_and_the_item_stays_open(env, alice):
    dm = env.mock.add_dm(alice)
    env.mock.post(dm, "old", user=alice)
    name = env.register({"dms": "all"})
    env.settle(dm)
    env.mock.post(dm, "need you", user=alice)
    seq = env.wait_items(name)[0]["seq"]
    with pytest.raises(SystemExit, match="unknown outcome 'hold'"):
        env.call("ack", name=name, seqs=[seq], outcome="hold")
    assert [i["seq"] for i in env.items(name)] == [seq]
    assert env.call("ack", name=name, seqs=[seq], outcome="held")["held"] == [seq]
    with pytest.raises(SystemExit, match="unknown outcome 'owner_replied'"):   # not for an agent to say
        env.call("ack", name=name, seqs=[seq], outcome="owner_replied")
    assert env.call("ack", seqs=[seq], outcome="owner_replied")["acked"] == [seq]   # Doorbell's own word
