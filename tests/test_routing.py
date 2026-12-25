"""Which Slack messages land in an agent's queue."""
import pytest

from conftest import clock_past, until
import time


def texts(item):
    return [m["text"] for m in item["messages"]]


def all_texts(env, name):
    return sorted(t for it in env.items(name) for t in texts(it))


# ---------- DMs ----------
def test_dm_all_routes_any_dm(env, alice, bob):
    dm_a, dm_b = env.mock.add_dm(alice), env.mock.add_dm(bob)
    name = env.register({"dms": "all"})
    env.mock.post(dm_a, "from alice", user=alice)
    env.mock.post(dm_b, "from bob", user=bob)
    env.wait_items(name, 2)
    assert all_texts(env, name) == ["from alice", "from bob"]


def test_dm_followed_routes_only_followed_users(env, alice, bob):
    dm_a, dm_b = env.mock.add_dm(alice), env.mock.add_dm(bob)
    name = env.register({"dms": "followed", "users": [alice]})
    env.mock.post(dm_a, "from alice", user=alice)
    env.mock.post(dm_b, "from bob", user=bob)
    env.wait_items(name)
    assert all_texts(env, name) == ["from alice"]
    env.settle(dm_a)
    assert env.mock.count("conversations.history", dm_b) == 0   # a DM nobody follows is never polled
    assert all_texts(env, name) == ["from alice"]


def test_dm_followed_by_handle(env):
    zelda = env.mock.add_user("zelda")     # handles must be unique in the shared workspace
    dm = env.mock.add_dm(zelda)
    name = env.register({"dms": "followed", "users": ["@zelda"]})
    env.mock.post(dm, "hi", user=zelda)
    assert texts(env.wait_items(name)[0]) == ["hi"]


def test_dm_none_routes_nothing_and_never_polls_the_dm(env, alice):
    dm = env.mock.add_dm(alice)
    general = env.mock.add_channel("dmnone")
    name = env.register({"dms": "none", "channels": [general], "users": [alice]})
    env.mock.post(dm, "ignored", user=alice)
    env.mock.post(general, "sentinel", user=alice)
    env.wait_items(name)
    assert all_texts(env, name) == ["sentinel"]
    assert env.mock.count("conversations.history", dm) == 0


def test_group_dm_only_for_agents_that_ask(env, alice):
    mpim = env.mock.add_group_dm()
    yes = env.register({"dms": "none", "group_dms": True})
    no = env.register({"dms": "none", "group_dms": False})
    env.mock.post(mpim, "group hello", user=alice)
    env.wait_items(yes)
    env.settle(mpim)
    assert env.items(no) == []


# ---------- channels ----------
def test_mention_in_channel(env, alice):
    ch = env.mock.add_channel("m1")
    name = env.register({"dms": "none", "channels": [ch]})
    env.mock.post(ch, "unrelated chatter", user=alice)
    env.mock.post(ch, f"<@{env.me}> can you look?", user=alice)
    its = env.wait_items(name)
    assert len(its) == 1 and texts(its[0]) == [f"<@{env.me}> can you look?"]
    assert its[0]["conversation"]["kind"] == "channel"


def test_mentions_can_be_switched_off(env, alice):
    ch = env.mock.add_channel("m2")
    name = env.register({"dms": "none", "channels": [ch], "mentions_of_me": False, "everyone_in": [],
                         "users": [alice]})
    env.mock.post(ch, f"<@{env.me}> ping", user=env.mock.add_user("carol"))
    env.mock.post(ch, "followed voice", user=alice)
    env.wait_items(name)
    assert all_texts(env, name) == ["followed voice"]


def test_followed_user_in_channel(env, alice, bob):
    ch = env.mock.add_channel("f1")
    name = env.register({"dms": "none", "channels": [ch], "users": [alice]})
    env.mock.post(ch, "bob is not followed", user=bob)
    env.mock.post(ch, "alice is followed", user=alice)
    env.wait_items(name)
    assert all_texts(env, name) == ["alice is followed"]


def test_channel_by_name_and_usergroup(env, alice, bob):
    # "#general" exists since daemon start; usergroup membership comes from usergroups.list
    env.mock.add_usergroup("oncall", [alice])
    name = env.register({"dms": "none", "channels": ["#general"], "usergroups": ["@oncall"]})
    env.mock.post(env.general, "bob, not in group", user=bob)
    env.mock.post(env.general, "alice, in group", user=alice)
    env.wait_items(name)
    assert all_texts(env, name) == ["alice, in group"]


def test_everyone_in_channel(env, alice, bob):
    ch = env.mock.add_channel("e1")
    name = env.register({"dms": "none", "everyone_in": [ch]})
    env.mock.post(ch, "anyone one", user=alice)
    env.mock.post(ch, "anyone two", user=bob)
    its = env.wait_items(name)
    until(lambda: len(env.items(name)[0]["messages"]) == 2, what="both merged")
    assert all_texts(env, name) == ["anyone one", "anyone two"]


def test_bot_messages_need_allow_bots(env):
    ch = env.mock.add_channel("b1")
    deaf = env.register({"dms": "none", "everyone_in": [ch]})
    ears = env.register({"dms": "none", "everyone_in": [ch], "allow_bots": ["B0BOT0001"]})
    env.mock.post(ch, "deploy finished", bot_id="B0BOT0001")
    env.wait_items(ears)
    env.settle(ch)
    assert env.items(deaf) == []


def test_ignored_subtypes_are_dropped(env, alice):
    ch = env.mock.add_channel("s1")
    name = env.register({"dms": "none", "everyone_in": [ch]})
    env.mock.post(ch, "alice joined", user=alice, subtype="channel_join")
    env.mock.post(ch, "real message", user=alice)
    env.wait_items(name)
    assert all_texts(env, name) == ["real message"]


def test_my_own_messages_are_not_queued(env, alice):
    dm = env.mock.add_dm(alice)
    name = env.register({"dms": "all"})
    env.mock.post(dm, "my own words", user=env.me)
    env.mock.post(dm, "their words", user=alice)
    env.wait_items(name)
    assert all_texts(env, name) == ["their words"]


def test_messages_before_registration_are_not_delivered(env, alice):
    ch = env.mock.add_channel("p1")
    clock_past(env.mock.post(ch, "old news", user=alice))
    name = env.register({"dms": "none", "everyone_in": [ch]})
    env.mock.post(ch, "fresh news", user=alice)
    env.wait_items(name)
    assert all_texts(env, name) == ["fresh news"]


def test_burst_larger_than_a_page_is_paginated(env, alice):
    ch = env.mock.add_channel("pg")
    name = env.register({"dms": "none", "everyone_in": [ch]})
    env.mock.max_page = 3
    try:
        for i in range(8):
            env.mock.post(ch, f"burst {i}", user=alice)
        until(lambda: env.items(name) and len(env.items(name)[0]["messages"]) == 8, what="8 messages")
    finally:
        env.mock.max_page = None
    assert texts(env.items(name)[0]) == [f"burst {i}" for i in range(8)]


# ---------- threads ----------
def test_thread_replies_in_a_thread_i_posted_in(env, alice):
    ch = env.mock.add_channel("t1")
    name = env.register({"dms": "none", "channels": [ch]})
    parent = env.mock.post(ch, "my question", user=env.me)
    env.wait_stored(ch, parent)
    env.mock.post(ch, "an answer nobody follows", user=alice, thread_ts=parent)
    it = env.wait_items(name)[0]
    assert it["thread_key"] == parent
    assert texts(it) == ["an answer nobody follows"]
    assert it["reply_to"] == {"channel_id": ch, "thread_ts": parent}
    assert [c["text"] for c in it["context"]] == ["my question"]
    assert it["context"][0]["is_me"]


def test_threads_im_in_can_be_switched_off(env, alice):
    ch = env.mock.add_channel("t2")
    name = env.register({"dms": "none", "channels": [ch], "threads_im_in": False})
    parent = env.mock.post(ch, "my question", user=env.me)
    env.wait_stored(ch, parent)
    env.mock.post(ch, "reply", user=alice, thread_ts=parent)
    env.settle(ch)
    assert env.items(name) == []


def test_replies_in_a_thread_an_agent_was_woken_for_follow_on(env, alice, bob):
    ch = env.mock.add_channel("t3")
    name = env.register({"dms": "none", "channels": [ch], "users": [alice]})
    parent = env.mock.post(ch, "alice starts a thread", user=alice)
    it = env.wait_items(name, claim=True)[0]
    env.call("ack", name=name, seqs=[it["seq"]], outcome="handled")
    env.mock.post(ch, "bob chimes in", user=bob, thread_ts=parent)
    it = env.wait_items(name)[0]
    assert it["thread_key"] == parent and texts(it) == ["bob chimes in"]


def test_fanout_to_two_agents_from_one_stored_fetch(env, alice):
    dm = env.mock.add_dm(alice)
    a, b = env.register({"dms": "all"}), env.register({"dms": "all"})
    env.mock.post(dm, "for both", user=alice)
    env.wait_items(a)
    env.wait_items(b)
    n = env.db().execute("SELECT count(*) FROM messages WHERE text='for both'").fetchone()[0]
    assert n == 1


def test_subscription_validation(env):
    with pytest.raises(SystemExit, match="unknown subscription keys"):
        env.call("register", name="bad1", sub={"nonsense": 1})
    with pytest.raises(SystemExit, match="dms must be"):
        env.call("register", name="bad2", sub={"dms": "sometimes"})
    with pytest.raises(SystemExit, match="unknown users"):
        env.call("register", name="bad3", sub={"users": ["@nobody-by-that-name"]})
    with pytest.raises(SystemExit, match="unknown channel"):
        env.call("register", name="bad4", sub={"channels": ["#nope"]})
    assert env.call("status")["agents"] == []


def test_sub_add_remove_changes_routing(env, alice):
    ch = env.mock.add_channel("sc")
    name = env.register({"dms": "none", "channels": [ch]})
    env.call("sub", name=name, action="add", key="users", values=[alice], why="test follow")
    assert env.agent(name)["sub"]["users"] == [alice]
    env.mock.post(ch, "now followed", user=alice)
    env.wait_items(name)
    env.call("sub", name=name, action="remove", key="users", values=[alice], why="test unfollow")
    assert env.agent(name)["sub"]["users"] == []


def test_first_message_of_a_new_dm_is_delivered(env, alice):
    # The DM appears (and is first read) only after its opening message was sent.
    name = env.register({"dms": "all"})
    dm = env.mock.add_dm(alice)
    env.mock.post(dm, "hi, first message ever", user=alice)
    items = env.wait_items(name)
    assert [m["text"] for m in items[0]["messages"]] == ["hi, first message ever"]


def test_first_read_skips_history_from_before_watching(env, alice):
    dm = env.mock.add_dm(alice)
    clock_past(env.mock.post(dm, "old news", user=alice))
    name = env.register({"dms": "all"})
    env.mock.post(dm, "fresh", user=alice)
    items = env.wait_items(name)
    env.settle(dm)
    assert [m["text"] for it in env.items(name) for m in it["messages"]] == ["fresh"]
    assert items


# ---------- self_channels: the owner talks to an agent ----------
def test_self_channel_delivers_what_the_owner_types(env, alice):
    self_dm = env.mock.add_dm(env.me)
    yes = env.register({"dms": "none", "self_channels": [self_dm]})
    no = env.register({"dms": "all"})
    env.mock.post(self_dm, "agent, summarise today", user=env.me)
    its = env.wait_items(yes)
    assert texts(its[0]) == ["agent, summarise today"] and its[0]["messages"][0]["is_me"]
    env.settle(self_dm)
    assert env.items(no) == []   # without the opt-in, my own messages stay mine


def test_self_channel_never_delivers_app_or_doorbell_posts(env):
    self_dm = env.mock.add_dm(env.me)
    name = env.register({"dms": "none", "self_channels": [self_dm]})
    env.mock.post(self_dm, "an agent's reply", user=env.me, app_id="A08SF47R6P4")
    env.mock.post(self_dm, "a bot's post", user=env.me, bot_id="B1")
    env.mock.post(self_dm, "typed", user=env.me)
    env.wait_items(name)
    env.settle(self_dm)
    assert all_texts(env, name) == ["typed"]


def test_self_channel_typing_adds_to_the_item_and_an_app_reply_resolves_it(env):
    self_dm = env.mock.add_dm(env.me)
    name = env.register({"dms": "none", "self_channels": [self_dm]})
    env.mock.post(self_dm, "first", user=env.me)
    env.wait_items(name)
    env.mock.post(self_dm, "second", user=env.me)
    until(lambda: all_texts(env, name) == ["first", "second"])
    assert len(env.items(name)) == 1      # typing again didn't resolve it as "owner replied"
    env.mock.post(self_dm, "done, here's the summary", user=env.me, app_id="A08SF47R6P4")
    until(lambda: env.items(name) == [])


def test_self_channels_validation_and_live_add(env):
    with pytest.raises(SystemExit, match="unknown channel"):
        env.call("register", name="bad5", sub={"self_channels": ["#nope"]})
    with pytest.raises(SystemExit, match="not a conversation you're in"):
        env.call("register", name="bad6", sub={"self_channels": ["C0NOTMINE"]})
    me_only = env.mock.add_channel("me-only", private=True)
    name = env.register({"dms": "none"})
    env.call("sub", name=name, action="add", key="self_channels", values=[me_only], why="talk to it")
    assert env.agent(name)["sub"]["self_channels"] == [me_only]
    env.mock.post(me_only, "hello agent", user=env.me)
    assert texts(env.wait_items(name)[0]) == ["hello agent"]


def test_one_unreadable_conversation_does_not_stop_the_others(make_env):
    env = make_env()
    env.add_identity()
    gone, other = env.mock.add_channel("gone"), env.mock.add_channel("other")
    name = env.register({"everyone_in": [gone, other]})
    for ch in (gone, other):
        until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                       (ch,)).fetchone(), 15, "first read")
    del env.mock.channels[gone]   # left or deleted: Slack refuses to read it
    until(lambda: env.db().execute("SELECT 1 FROM audit WHERE kind='poll_error'").fetchone(), 15, "the error")
    env.mock.post(other, "still arrives", user=env.mock.add_user("u"))
    [item] = env.wait_items(name)
    assert item["messages"][0]["text"] == "still arrives"


def test_a_deleted_thread_is_unwatched_and_others_are_still_read(make_env):
    env = make_env(config={"history_page": 1})
    env.add_identity()
    ch = env.mock.add_channel("threads")
    name = env.register({"everyone_in": [ch]})
    until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                   (ch,)).fetchone(), 15, "first read")
    u = env.mock.add_user("u2")
    first, second = env.mock.post(ch, "one", user=env.me), env.mock.post(ch, "two", user=env.me)
    env.mock.post(ch, "newest", user=u)   # both threads are now outside the history window
    env.wait_items(name)
    for p in (first, second):
        until(lambda: env.db().execute("SELECT 1 FROM thread_watch WHERE parent_ts=?", (p,)).fetchone(),
              15, "watched")
    with env.mock.lock:
        msgs = env.mock.channels[ch]["messages"]
        msgs.remove(next(m for m in msgs if m["ts"] == first))
    until(lambda: not env.db().execute("SELECT 1 FROM thread_watch WHERE parent_ts=?", (first,)).fetchone(),
          15, "unwatched")
    env.mock.post(ch, "a late reply", user=u, thread_ts=second)
    until(lambda: any(m["text"] == "a late reply" for i in env.items(name) for m in i["messages"]), 15, "reply")


def test_a_long_thread_burst_and_a_long_channel_backlog_lose_nothing(make_env):
    env = make_env()
    env.add_identity()
    thread_ch, busy = env.mock.add_channel("long-thread"), env.mock.add_channel("busy")
    name = env.register({"everyone_in": [thread_ch, busy]})
    for ch in (thread_ch, busy):
        until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                       (ch,)).fetchone(), 15, "first read")
    u = env.mock.add_user("talker")
    parent = env.mock.post(thread_ch, "parent", user=u)
    env.wait_items(name)
    env.mock.max_page = 3   # Slack returns short pages: more than 5 of them, and several of replies
    with env.mock.lock:     # all of it arrives between two reads
        for i in range(20):
            env.mock.post(thread_ch, f"reply {i}", user=u, thread_ts=parent)
        for i in range(30):
            env.mock.post(busy, f"message {i}", user=u)
    until(lambda: env.db().execute("SELECT count(*) n FROM deliveries").fetchone()["n"] == 51, 45, "every message")


def test_context_of_a_long_thread_is_its_latest_messages(env, alice):
    ch = env.mock.add_channel(f"ctx-{alice}")
    name = env.register({"everyone_in": [ch]})
    until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                   (ch,)).fetchone(), 15, "first read")
    parent = env.mock.post(ch, "parent", user=alice)
    for i in range(60):
        env.mock.post(ch, f"r{i}", user=alice, thread_ts=parent)
    until(lambda: sum(len(i["messages"]) for i in env.items(name)) == 61, 45, "the thread")
    env.call("ack", name=name, seqs=[i["seq"] for i in env.items(name)])
    ts = env.mock.post(ch, "newest", user=alice, thread_ts=parent)
    env.wait_stored(ch, ts)
    def reads():   # those of `inbox`; the poller asks for 200
        with env.mock.lock:
            return sum(1 for c in env.mock.calls if c["method"] == "conversations.replies"
                       and c["params"]["channel"] == ch and c["params"]["limit"] == "999")
    before = reads()
    [item] = env.items(name)
    assert texts(item) == ["newest"]
    assert [m["text"] for m in item["context"]] == [f"r{i}" for i in range(48, 60)]
    assert reads() == before + 1   # however long the thread is


@pytest.mark.parametrize("length, want", [(30, range(18, 30)), (3000, range(2990, 3000))])
def test_context_of_a_thread_doorbell_never_stored_costs_a_bounded_number_of_reads(length, want):
    """In-process: replies one hour apart, so a day holds 24; Slack pages of 100."""
    import asyncio
    from types import SimpleNamespace
    from doorbell import server
    step = 3600 if length == 30 else 8640   # ten in the last day
    replies = [{"ts": f"{1700000000 + step * (i + 1)}.000001", "text": f"r{i}"} for i in range(length)]
    first, calls = f"{1700000000 + step * length + 60}.000001", []

    async def api(ident, method, oldest=None, cursor=None, **p):
        calls.append(oldest)
        got, at = [m for m in replies if m["ts"] > (oldest or "0")], int(cursor or 0)
        return {"messages": got[at:at + 100],
                "response_metadata": {"next_cursor": str(at + 100) if at + 100 < len(got) else ""}}
    d = SimpleNamespace(api=api, q=lambda *a: [])
    got = asyncio.run(server.recent_thread(d, "U012ABCDEF", "C1", "1700000000.000001", first))
    assert [m["text"] for m in got][-len(want):] == [f"r{i}" for i in want]
    assert len(calls) <= 1 + server.CONTEXT_PAGES


def test_an_edited_message_shows_its_new_text(env, alice):
    ch = env.mock.add_channel(f"edit-{alice}")
    name = env.register({"everyone_in": [ch]})
    until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                   (ch,)).fetchone(), 15, "first read")

    def edit(ts, text):
        with env.mock.lock:
            m = next(m for m in env.mock.channels[ch]["messages"] if m["ts"] == ts)
            m.update(text=text, edited={"user": alice, "ts": ts})
    top = env.mock.post(ch, "delete it", user=alice)
    env.wait_items(name)
    reply = env.mock.post(ch, "today", user=alice, thread_ts=top)
    env.wait_items(name, n=2)
    edit(top, "do not delete it")
    edit(reply, "tomorrow")
    until(lambda: [texts(i) for i in env.items(name)] == [["do not delete it"], ["tomorrow"]], 15, "the edits")
    assert len(env.items(name)) == 2   # nothing is delivered again


def test_a_failed_reply_read_does_not_lose_another_threads_replies(make_env):
    env = make_env()
    env.add_identity()
    ch = env.mock.add_channel("two-threads")
    name = env.register({"everyone_in": [ch]})
    until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                   (ch,)).fetchone(), 15, "first read")
    u = env.mock.add_user("u3")
    older, newer = env.mock.post(ch, "older", user=u), env.mock.post(ch, "newer", user=u)
    env.wait_items(name)
    real, failed = env.mock.m_conversations_replies, []

    def flaky(p):   # Slack fails the second thread's read, a few times
        if p["ts"] == older and len(failed) < 2:
            failed.append(1)
            raise KeyError("internal_error")
        return real(p)
    env.mock.m_conversations_replies = flaky
    with env.mock.lock:
        env.mock.post(ch, "reply in the older one", user=u, thread_ts=older)
        env.mock.post(ch, "reply in the newer one", user=u, thread_ts=newer)

    def got():
        rows = env.db().execute("SELECT m.text FROM deliveries d JOIN messages m USING(channel, ts)")
        return {"reply in the older one", "reply in the newer one"} <= {r["text"] for r in rows}
    until(got, 30, "both replies")


@pytest.mark.parametrize("how", ["outage", "restart"])
def test_a_conversation_opened_while_the_list_could_not_be_read_loses_nothing(make_env, how):
    env = make_env()
    env.add_identity()
    seen = env.mock.add_channel("seen")
    name = env.register({"dms": "all", "channels": [seen]})
    until(lambda: env.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                   (seen,)).fetchone(), 15, "first read")
    if how == "outage":
        env.mock.errors["users.conversations"] = "internal_error"
    else:
        env.stop_daemon()
    u = env.mock.add_user("newcomer")
    env.mock.post(env.mock.add_dm(u), "first contact", user=u)
    time.sleep(3)   # longer than two list refreshes (0.5 s apart here)
    if how == "outage":
        del env.mock.errors["users.conversations"]
    else:
        env.start()
    [item] = env.wait_items(name)
    assert texts(item) == ["first contact"]
