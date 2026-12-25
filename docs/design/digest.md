# `doorbell digest`

Status: implemented in `doorbell/digest.py`.

`status` shows the daemon and `log` shows events. Neither answers "what came in, and what is
still mine to do?". `digest` does, from what Doorbell already has on this machine.

```
doorbell digest [--since 24h] [--text] [--json]
```

It only reads. It makes no Slack call, calls no model, posts nothing and changes nothing (it
doesn't count as contact from any agent).

## What is listed

Every item of every registered agent that is still open (queued, held or stuck), however old,
plus the closed items whose latest message arrived within `--since` (default `24h`; also
`30m`, `7d` or a number of seconds). Items are grouped by agent, then by conversation.

| Group | Meaning | Unanswered |
|---|---|---|
| `waiting` (for you) | Closed by the agent as `escalated` or `drafted`, and no reply from you seen since | yes |
| `held` | Kept open for you (`ack --outcome held`) | yes |
| `stuck` | No agent resolved it | yes |
| `queued` | Pending or claimed: still with the agent | yes |
| `answered` | `replied`, `reacted`, `scheduled` or `owner_replied`; or `escalated` or `drafted` followed by a reply | no |
| `handled` | Closed with `handled`, the default of `ack`, or with a word of your own that an earlier version accepted | no |
| `ignored` | Closed with `ignored` | no |

An item that `requeue` merged into an older one isn't listed: its messages are in that one.

The **oldest unanswered item** is the one, in the four unanswered groups, whose first message
is oldest.

A draft in Doorbell that you approved counts as a reply. A rejected one does not: the item
stays `waiting` until you reply.

## Seeing your reply to an escalated or drafted item

The item is already closed, so Doorbell records nothing on it when you reply. `digest` looks
for a later message of yours in the same conversation and thread among the stored messages,
with the rule that resolves open items. So an item can show as `waiting` although you dealt
with it when:

- you answered with a reaction only, or somewhere else;
- you replied while nothing was watching that conversation (no live agent);
- the reply is older than `message_retention` (7 days) and was dropped.

In an agent's `self_channels`, what you type is an instruction to the agent, so it doesn't
count; a reply posted by an app or by Doorbell does.

## Text and privacy

Message text and `ack` notes (which often quote the message) appear only with `--text`,
and so does an outcome that isn't one of the known words (`outcome` is `null` without it).
Without it the output has names, counts, times and permalinks. Text is kept for closed items
only as long as `message_retention`. Terminal output drops control and invisible format
characters from names and text.

Items of a deregistered or purged agent are deleted with it, so they aren't listed. A message
that reached several agents is listed under each.

## `--json`

```json
{"since": 1800000000.0, "until": 1800086400.0,
 "totals": {"waiting": 1, "held": 0, "stuck": 0, "queued": 0, "answered": 0, "handled": 0, "ignored": 0},
 "oldest_unanswered": {"agent": "main", "seq": 4, "status": "waiting", "channel": "D012ABCDEF", "first_ts": "...", "permalink": "..."},
 "agents": [{"agent": "main", "totals": {},
   "conversations": [{"channel": "D012ABCDEF", "kind": "im", "name": null, "with": "Alex", "totals": {},
     "items": [{"seq": 4, "status": "waiting", "outcome": "escalated", "messages": 2,
                "first_ts": "...", "last_ts": "...", "permalink": "...",
                "note": "with --text", "text": [{"user": "Alex", "text": "with --text"}]}]}]}]}
```
