"""Fixtures: a mock Slack workspace plus a real `doorbell daemon` subprocess in a temp state dir.

`shared` is one daemon + mock for most tests (daemon start-up and the 1s poll tick dominate the
runtime). Tests keep isolated by using their own users, DMs, channels and agent names, and by
deregistering their agents afterwards. Tests that need a pristine daemon use `make_env`.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
from mock_slack import MockSlack  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FAST = {"poll_tick": 0.2, "cadence_hot": 0.2, "cadence_warm": 0.2, "cadence_cold": 0.2,
        "thread_watch_every": 0.2, "convlist_every": 0.5, "lifecycle_every": 0.25, "rate_per_min": 60000,
        # Slack's per-app pools are lifted like rate_per_min: the shared test env collects many
        # conversations, and the real 50/min would stretch idle reads past the tests' timeouts.
        "pool_history": 1e6, "pool_search": 1e6,
        "lease": 1.5, "max_attempts": 2, "notify": False}


def clock_past(ts):
    """Wait until the system clock has moved past `ts`. Windows before Python 3.13 has a ~16 ms
    clock, so two things done in a row can get the same timestamp."""
    while time.time() <= float(ts):
        time.sleep(0.001)


def until(fn, timeout=30, what="condition", step=0.1, explain=None):
    """`explain`: called at the timeout; what it returns is added to the failure."""
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception as e:   # noqa: BLE001 - the daemon may not be up yet
            last = e
        time.sleep(step)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}" + (f" ({last!r})" if last else "")
                         + (f"\n{explain()}" if explain else ""))


class Env:
    """One isolated doorbell state dir + mock Slack + daemon process."""

    def __init__(self, scopes=None, config=None):
        self.home = Path(tempfile.mkdtemp(prefix="dbl-", dir=tempfile.gettempdir()))
        self.endpoint = self.home / "endpoint.json"
        self.mock = MockSlack(scopes).start()
        self.config = {**FAST, **(config or {})}
        self.proc = None
        self.token_file = self.home / "token"
        self.token_file.write_text("xoxp-1111-2222-mocktoken\n")
        self.token_file.chmod(0o600)
        self.me = self.mock.me
        self.agents = []

    # ---- process control
    @property
    def env(self):
        return {**os.environ, "DOORBELL_HOME": str(self.home), "DOORBELL_ENDPOINT": str(self.endpoint),
                "DOORBELL_SLACK_API": self.mock.url,
                "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")}

    def start(self):
        (self.home / "config.yaml").write_text(yaml.safe_dump(self.config))
        self.proc = subprocess.Popen([sys.executable, "-m", "doorbell", "daemon"], env=self.env, cwd=self.home,
                                     stdout=open(self.home / "daemon.log", "a"), stderr=subprocess.STDOUT)
        until(lambda: self.endpoint.exists() and self.call("status"), 30, "daemon endpoint")
        return self

    def stop_daemon(self):
        """Stop the daemon, keeping the state folder (start() brings it back)."""
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
                raise AssertionError("the daemon did not stop within 30 s of SIGTERM")
        self.endpoint.unlink(missing_ok=True)

    def stop(self):
        self.stop_daemon()
        self.mock.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    # ---- talking to the daemon
    def call(self, op, **req):
        """In-process call (fast). Raises SystemExit('error: ...') on daemon errors."""
        from doorbell import cli, config
        old = config.ENDPOINT
        config.ENDPOINT = self.endpoint
        try:
            return cli.call(op, **req)
        finally:
            config.ENDPOINT = old

    def cli(self, *args, stdin=None, cwd=None, check=True, timeout=60):
        r = subprocess.run([sys.executable, "-m", "doorbell", *map(str, args)], env=self.env, input=stdin or "",
                           cwd=cwd or self.home, capture_output=True, text=True, timeout=timeout)
        if check and r.returncode != 0:
            raise AssertionError(f"doorbell {' '.join(map(str, args))} failed ({r.returncode}): {r.stderr}")
        return r

    def popen(self, *args, cwd=None):
        return subprocess.Popen([sys.executable, "-m", "doorbell", *map(str, args)], env=self.env,
                                cwd=cwd or self.home, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def db(self):
        db = sqlite3.connect(f"file:{self.home / 'doorbell.db'}?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    # ---- setup helpers
    def add_identity(self):
        return self.call("identity_add", token_file=str(self.token_file))

    def register(self, sub=None, name=None, **kw):
        name = name or f"agent-{uuid.uuid4().hex[:6]}"
        res = self.call("register", name=name, sub=sub or {}, **kw)
        self.agents.append(name)
        # A message posted right away must get a later timestamp than the registration, or it
        # counts as older than the agent.
        clock_past(res["agent"]["floor_ts"])
        return name

    def deregister_all(self):
        for a in self.call("status")["agents"]:
            self.call("deregister", name=a["name"])
        self.agents.clear()

    def items(self, name, claim=False):
        return self.call("inbox", name=name, claim=claim)["items"]

    def wait_items(self, name, n=1, timeout=30, claim=False):
        until(lambda: len(self.items(name)) >= n, timeout, f"{n} item(s) for {name}")
        return self.items(name, claim=claim)

    def agent(self, name):
        return next((a for a in self.call("status")["agents"] if a["name"] == name), None)

    def wait_stored(self, channel, ts, timeout=30):
        """The daemon has fetched this message (it is in the messages table)."""
        until(lambda: self.db().execute("SELECT 1 FROM messages WHERE channel=? AND ts=?", (channel, ts))
              .fetchone(), timeout, f"message {ts} stored")

    def settle(self, channel, timeout=30):
        """Wait for two more polls of a conversation, so anything posted before now has been routed."""
        t = time.time()
        until(lambda: self.mock.count("conversations.history", channel, since=t) >= 2, timeout,
              f"two polls of {channel}")

    def wait_delivered(self, name, n, timeout=45):
        """Wait until `n` messages were queued for an agent (in items of any state). A failure says
        what became of each message, and whether the missing ones still come: late is not lost."""
        def count():
            return self.db().execute("SELECT count(*) FROM deliveries d JOIN agents a ON a.id=d.agent_id "
                                     "WHERE a.name=?", (name,)).fetchone()[0]
        until(lambda: count() >= n, timeout, f"{n} messages for {name}",
              explain=lambda: self.explain(name, n, count))
        assert count() == n

    def explain(self, name, n, count, linger=60):
        """Slack's messages against what the daemon stored and queued, and where it stands."""
        out = [f"{count()} of {n} queued at {time.time():.3f}; daemon exit code {self.proc.poll()}"]
        db = self.db()
        agent = db.execute("SELECT * FROM agents WHERE name=?", (name,)).fetchone()
        out.append(f"agent: {dict(agent)}")
        with self.mock.lock:
            messages = {c: [dict(m) for m in v["messages"]] for c, v in self.mock.channels.items()}
            calls = [dict(c) for c in self.mock.calls]
        stored = {(r["channel"], r["ts"]): r["fetched_at"] for r in db.execute("SELECT * FROM messages")}
        queued = {(r["channel"], r["ts"]): r["item_seq"] for r in
                  db.execute("SELECT * FROM deliveries WHERE agent_id=?", (agent["id"],))}
        watched = {c["params"].get("channel") for c in calls if c["t"] >= agent["created_at"]} & set(messages)
        for ch in sorted(watched):
            new = [m for m in messages[ch] if m["ts"] > agent["floor_ts"]]
            if not new:
                continue
            out.append(f"{ch}: conv {[dict(r) for r in db.execute('SELECT * FROM conv WHERE channel=?', (ch,))]}")
            twice = {t for t in (m["ts"] for m in messages[ch]) if sum(m["ts"] == t for m in messages[ch]) > 1}
            if twice:
                out.append(f"  THE MOCK GAVE TWO MESSAGES THE SAME ts: {sorted(twice)}")
            out += [f"  thread {dict(r)}" for r in db.execute("SELECT * FROM thread_watch WHERE channel=?", (ch,))]
            for m in new:
                key = (ch, m["ts"])
                state = f"item {queued[key]}" if key in queued else "NOT QUEUED"
                state += f", stored {stored[key]:.3f}" if key in stored else ", NOT STORED"
                out.append(f"  {m['ts']} {m['text'][:30]!r} thread={m.get('thread_ts')}: {state}")
            mine = [c for c in calls if c["params"].get("channel") == ch and c["t"] >= agent["created_at"]]
            out.append(f"  {len(mine)} reads, the first and last ten:")
            out += [f"    {c['t']:.3f} {c['method']} {c['params']}" for c in mine[:10] + mine[10:][-10:]]
        out.append(f"all calls in the last 10 s: {sum(c['t'] > time.time() - 10 for c in calls)}")
        out += [f"audit: {r['ts']:.3f} {r['kind']} {r['detail']}" for r in db.execute(
            "SELECT * FROM audit WHERE kind NOT IN ('deliver','resolve') ORDER BY ts DESC LIMIT 15")]
        t = time.time()
        while time.time() < t + linger and count() < n:
            time.sleep(0.1)
        out.append(f"VERDICT: late, all there {time.time() - t:.1f} s after the timeout" if count() >= n else
                   f"VERDICT: lost, {n - count()} still missing {linger} s after the timeout")
        return "\n".join(out)

    def resolved(self):
        return [json.loads(r["detail"]) | {"agent": r["agent"]} for r in
                self.db().execute("SELECT * FROM audit WHERE kind='resolve' ORDER BY ts")]


@pytest.fixture
def make_env():
    envs = []

    def make(**kw):
        e = Env(**kw)
        envs.append(e)
        return e.start()
    yield make
    for e in envs:
        e.stop()


@pytest.fixture(scope="session")
def shared():
    e = Env()
    e.start()
    e.add_identity()
    # Have the first conversation list behind us (a throwaway agent), so later tests' conversations
    # count as new ones.
    e.general = e.mock.add_channel("general")
    prime = e.register({"dms": "none", "channels": [e.general]}, name="prime")
    until(lambda: e.db().execute("SELECT 1 FROM conv WHERE channel=? AND cursor IS NOT NULL",
                                 (e.general,)).fetchone(), 15, "priming poll")
    e.deregister_all()
    yield e
    e.stop()


@pytest.fixture
def env(shared):
    shared.deregister_all()
    yield shared
    shared.deregister_all()


@pytest.fixture
def alice(env):
    return env.mock.add_user("alice")


@pytest.fixture
def bob(env):
    return env.mock.add_user("bob")
