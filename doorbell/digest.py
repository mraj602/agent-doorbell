"""`doorbell digest`: what came in and what is still waiting, from Doorbell's own database.

Spec: docs/design/digest.md. `collect` runs in the daemon and only reads: no Slack call, no
write. `render` is the terminal output.
"""
import json
import re
import time
import unicodedata

UNANSWERED = ("waiting", "held", "stuck", "queued")
GROUPS = UNANSWERED + ("answered", "handled", "ignored")
LABELS = {"waiting": "waiting for you"}
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def seconds(text):
    """`24h`, `30m`, `7d`, `90s` or a number of seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", str(text).lower())
    if not m:
        raise ValueError(f"can't read the duration {text!r}; use e.g. 30m, 24h or 7d")
    return float(m.group(1)) * UNITS[m.group(2) or "s"]


def replied_since(d, a, it, first_ts_of_item):
    """Whether a later message of the owner's (stored by the daemon) answers a closed item."""
    ident, ch = a["identity"], it["channel"]
    self_channel = ch in d.resolve_channels(ident, json.loads(a["sub_json"] or "{}").get("self_channels"))
    for r in d.q("SELECT ts, thread_ts, app_id, bot_id FROM messages WHERE identity=? AND channel=? AND user=? "
                 "AND ts>?", ident, ch, ident, it["last_ts"]):
        key = r["thread_ts"] if r["thread_ts"] and r["thread_ts"] != r["ts"] else "main"
        if key != it["thread_key"] and not (key != "main" and key in first_ts_of_item):
            continue
        by_hand = not (r["app_id"] or r["bot_id"]
                       or d.q1("SELECT 1 FROM sent WHERE identity=? AND channel=? AND ts=?", ident, ch, r["ts"]))
        if not (self_channel and by_hand):
            return True
    return False


def group_of(d, a, it, stamps):
    if it["state"] in ("held", "stuck"):
        return it["state"]
    if it["state"] != "done":
        return "queued"
    outcome = it["outcome"]
    if outcome in ("escalated", "drafted"):
        sent = d.q1("SELECT 1 FROM drafts WHERE item_seq=? AND state='sent'", it["seq"])
        return "answered" if sent or replied_since(d, a, it, stamps) else "waiting"
    return outcome if outcome in ("ignored", "handled") else "answered"


def who(d, uid):
    r = d.q1("SELECT real_name, name FROM users_cache WHERE user_id=?", uid) if uid else None
    return (r["real_name"] or r["name"]) if r else uid


def collect(d, since, text=False):
    from .server import permalink
    now = time.time()
    lo = now - since
    totals = dict.fromkeys(GROUPS, 0)
    agents, oldest = [], None
    for a in d.q("SELECT * FROM agents ORDER BY name"):
        team = d.q1("SELECT team_url FROM identities WHERE user_id=?", a["identity"])
        team_url = (team["team_url"] if team else None) or ""
        convs = {}
        for it in d.q("SELECT * FROM items WHERE agent_id=? AND (state!='done' OR CAST(last_ts AS REAL)>=?) "
                      "ORDER BY seq", a["id"], lo):
            stamps = sorted(r["ts"] for r in d.q("SELECT ts FROM item_msgs WHERE item_seq=?", it["seq"]))
            first = stamps[0] if stamps else it["last_ts"]
            group = group_of(d, a, it, stamps)
            ch = it["channel"]
            conv = convs.get(ch)
            if not conv:
                c = d.q1("SELECT * FROM conv WHERE identity=? AND channel=?", a["identity"], ch)
                conv = convs[ch] = {"channel": ch, "kind": c["kind"] if c else None,
                                    "name": c["name"] if c and c["kind"] != "im" else None,
                                    "with": who(d, c["other_user"]) if c else None,
                                    "totals": dict.fromkeys(GROUPS, 0), "items": []}
            thread = it["thread_key"] if it["thread_key"] != "main" else None
            row = {"seq": it["seq"], "status": group, "outcome": it["outcome"], "messages": len(stamps),
                   "first_ts": first, "last_ts": it["last_ts"],
                   "permalink": permalink(team_url, ch, first, thread)}
            if text:
                row["note"] = it["note"]
                row["text"] = [{"user": who(d, m["user"] or m["bot_id"]), "text": m["text"]} for m in d.q(
                    "SELECT m.user, m.bot_id, m.text FROM item_msgs im JOIN messages m ON m.channel=im.channel "
                    "AND m.ts=im.ts AND m.identity=? WHERE im.item_seq=? ORDER BY m.ts", a["identity"], it["seq"])]
            conv["items"].append(row)
            conv["totals"][group] += 1
            totals[group] += 1
            if group in UNANSWERED and (not oldest or float(first) < float(oldest["first_ts"])):
                oldest = {"agent": a["name"], "seq": it["seq"], "status": group, "channel": ch, "first_ts": first,
                          "permalink": row["permalink"]}
        if convs:
            agents.append({"agent": a["name"], "conversations": list(convs.values()),
                           "totals": {g: sum(c["totals"][g] for c in convs.values()) for g in GROUPS}})
    return {"since": lo, "until": now, "totals": totals, "oldest_unanswered": oldest, "agents": agents}


def clean(s, limit=None):
    """One printable line: names and messages are written by other people."""
    s = " ".join(str(s or "").split())
    s = "".join(c for c in s if c in "\u200c\u200d" or unicodedata.category(c)[0] != "C"
                and unicodedata.category(c) not in ("Zl", "Zp"))
    return s[:limit] + " [cut]" if limit and len(s) > limit else s


def age(seconds_):
    m = max(0, int(seconds_ // 60))
    if m < 60:
        return f"{m}m"
    if m < 48 * 60:
        return f"{m // 60}h {m % 60}m"
    return f"{m // (24 * 60)}d"


def place(conv):
    if conv["kind"] == "im":
        return f"DM with {clean(conv['with']) or conv['channel']}"
    if conv["kind"] == "mpim":
        return f"group DM {clean(conv['name']) or conv['channel']}"
    return f"#{clean(conv['name'])}" if conv["name"] else conv["channel"]


def counts(totals):
    return ", ".join(f"{LABELS.get(g, g)} {totals[g]}" for g in GROUPS)


def render(res):
    now = res["until"]
    lines = [f"Since {time.strftime('%Y-%m-%d %H:%M', time.localtime(res['since']))} (open items of any age)",
             counts(res["totals"])]
    o = res["oldest_unanswered"]
    if o:
        lines.append(f"Oldest unanswered: #{o['seq']} ({clean(o['agent'])}, {LABELS.get(o['status'], o['status'])}), "
                     f"{age(now - float(o['first_ts']))} old  {clean(o['permalink'])}")
    if not res["agents"]:
        lines.append("Nothing to show.")
    for a in res["agents"]:
        lines += ["", f"{clean(a['agent'])}: {counts(a['totals'])}"]
        for c in a["conversations"]:
            lines.append(f"  {place(c)}")
            for i in sorted(c["items"], key=lambda i: (GROUPS.index(i["status"]), float(i["first_ts"]))):
                lines.append(f"    #{i['seq']:<5} {LABELS.get(i['status'], i['status']):<16}"
                             f"{age(now - float(i['first_ts'])):>7} ago  {clean(i['permalink'])}")
                for m in i.get("text") or []:
                    lines.append(f"           {clean(m['user'])}: {clean(m['text'], 300)}")
                if i.get("note"):
                    lines.append(f"           note: {clean(i['note'], 300)}")
    return "\n".join(lines)
