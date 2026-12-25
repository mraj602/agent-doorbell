"""`doorbell digest` (docs/design/digest.md)."""
import json
import time

import pytest

from doorbell import digest


@pytest.fixture
def box(env, alice):
    dm = env.mock.add_dm(alice)
    env.mock.post(dm, "old", user=alice)
    name = env.register({"dms": "all"})
    env.settle(dm)

    def item(text):
        ts = env.mock.post(dm, text, user=alice)
        ts = ts["ts"] if isinstance(ts, dict) else ts
        env.wait_stored(dm, ts)
        return env.wait_items(name)[0]["seq"], ts

    def mine(text, **kw):
        ts = env.mock.post(dm, text, user=env.me, **kw)
        ts = ts["ts"] if isinstance(ts, dict) else ts
        env.wait_stored(dm, ts)

    def get(**kw):
        return env.call("digest", since=3600, **kw)

    def statuses(res):
        return {i["seq"]: i["status"] for a in res["agents"] for c in a["conversations"] for i in c["items"]}

    box = type("Box", (), {})()
    box.env, box.name, box.dm, box.item, box.mine = env, name, dm, item, mine
    box.get, box.statuses = get, statuses
    return box


def test_groups_oldest_unanswered_and_permalinks(box):
    env, name = box.env, box.name
    seqs = {}
    for outcome in ("ignored", "escalated", "handled", "replied", "held"):
        seqs[outcome] = box.item(f"secret-{outcome}")[0]
        env.call("ack", name=name, seqs=[seqs[outcome]], outcome=outcome, note=f"note-{outcome}")
    seqs["queued"] = box.item("secret-queued")[0]
    res = box.get()
    assert box.statuses(res) == {seqs["ignored"]: "ignored", seqs["escalated"]: "waiting",
                                 seqs["handled"]: "handled", seqs["replied"]: "answered",
                                 seqs["held"]: "held", seqs["queued"]: "queued"}
    assert res["totals"] == {"waiting": 1, "held": 1, "stuck": 0, "queued": 1, "answered": 1, "handled": 1,
                             "ignored": 1}
    assert res["oldest_unanswered"]["seq"] == seqs["escalated"]
    assert f"/archives/{box.dm}/p" in res["oldest_unanswered"]["permalink"]
    conv = res["agents"][0]["conversations"][0]
    assert conv["channel"] == box.dm and conv["kind"] == "im"


def test_text_and_notes_only_when_asked(box):
    seq = box.item("the launch code is 1234")[0]
    box.env.call("ack", name=box.name, seqs=[seq], outcome="escalated", note="asks for the launch code")
    for args in ([], ["--json"]):
        assert "launch" not in box.env.cli("digest", *args).stdout
        shown = box.env.cli("digest", "--text", *args).stdout
        assert "the launch code is 1234" in shown and "asks for the launch code" in shown
    assert json.loads(box.env.cli("digest", "--json").stdout)["totals"]["waiting"] == 1


def test_a_later_reply_of_mine_turns_waiting_into_answered(box):
    seq = box.item("can you look?")[0]
    box.env.call("ack", name=box.name, seqs=[seq], outcome="escalated")
    assert box.statuses(box.get())[seq] == "waiting"
    box.mine("done")
    assert box.statuses(box.get())[seq] == "answered"


def test_reads_only(box):
    seq = box.item("hello")[0]
    before = box.env.db().execute("SELECT * FROM items WHERE seq=?", (seq,)).fetchone()
    seen = box.env.agent(box.name)["last_seen"]
    since = time.time()
    box.get(text=True)
    assert tuple(box.env.db().execute("SELECT * FROM items WHERE seq=?", (seq,)).fetchone()) == tuple(before)
    assert box.env.agent(box.name)["last_seen"] == seen
    assert not [c for c in box.env.mock.calls if c["t"] >= since and c["method"] in
                ("users.info", "conversations.replies", "chat.postMessage", "search.messages")]


def test_since_drops_old_closed_items_but_keeps_open_ones(box):
    closed = box.item("first")[0]
    box.env.call("ack", name=box.name, seqs=[closed], outcome="ignored")
    held = box.item("second")[0]
    box.env.call("ack", name=box.name, seqs=[held], outcome="held")
    time.sleep(1.1)
    assert box.statuses(box.env.call("digest", since=1)) == {held: "held"}


def test_durations():
    assert [digest.seconds(x) for x in ("90", "90s", "30m", "24h", "7d")] == [90, 90, 1800, 86400, 604800]
    with pytest.raises(ValueError):
        digest.seconds("yesterday")


def test_output_has_no_control_or_reordering_characters():
    assert digest.clean("a\x1b[31m\u202eb\nc") == "a[31mb c"


def test_an_outcome_in_free_words_is_no_way_around_text(box):
    import sqlite3
    seq = box.item("hello")[0]
    box.env.call("ack", name=box.name, seqs=[seq], outcome="handled")
    db = sqlite3.connect(box.env.home / "doorbell.db", timeout=10)
    db.execute("UPDATE items SET outcome='told them the launch code' WHERE seq=?", (seq,))   # an older version
    db.commit()
    db.close()
    res = box.get()
    assert "launch" not in json.dumps(res) and box.statuses(res)[seq] == "handled"
    assert "launch code" in json.dumps(box.get(text=True))


@pytest.mark.parametrize("since,code", [("yesterday", 1), ("9" * 400, 0), ("99999999d", 0)])
def test_odd_durations_never_end_in_a_traceback(env, since, code):
    r = env.cli("digest", "--since", since, check=False)
    assert r.returncode == code and "Traceback" not in r.stderr


def test_a_merged_item_is_not_listed_as_handled(box):
    held = box.item("first")[0]
    box.env.call("ack", name=box.name, seqs=[held], outcome="held")
    newer = box.item("second")[0]
    assert box.env.call("retry", seqs=[held])["merged"] == [newer]
    res = box.get()
    assert box.statuses(res) == {held: "queued"} and res["totals"]["handled"] == 0
