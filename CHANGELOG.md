# Changelog

All notable changes to Agent Doorbell are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Setting the computer's clock back no longer stops Doorbell reading Slack for as long as the jump.
- A message is stored and queued in one step. Before, a failed Slack lookup or a stop of the daemon
  between the two left a message that was never delivered.
- Thread replies are no longer lost when a later read in the same pass fails (a rate limit or a
  server error), or the daemon stops in the middle of it. The next pass goes on with the threads
  that were not read yet.
- One conversation or thread that Slack can't return (you left the channel, it was deleted, a
  lasting server error) no longer stops every other conversation from being read. It alone is
  tried again later; a deleted thread is no longer watched.
- No more lost messages after a long gap or a burst: replies past the first 200 of a thread and
  conversation messages past the first 1000 are now read too, and so are the threads under them.
- The context of an item in a long thread is the thread's latest messages, not the ones near its start.
- A message edited after it was queued is shown with its new text (thread replies, and messages
  still within the conversation's latest page). It is not delivered again. `doorbell review` says so
  when a message was edited after the draft that answers it. Deleted messages are still shown as they
  were.
- A new conversation that appeared while Doorbell could not list conversations (a Slack outage, or
  the daemon being down for more than a few minutes) is now read from the last good listing, so its
  first messages are not skipped.
- Messages sent after an agent was registered, or a channel was added to its subscription, but before
  Doorbell read that conversation for the first time are now delivered. Before, the first read
  started from the newest message it found and skipped them. That took a second or two on a short
  watch list, minutes on a long one.
- A channel followed again after a while is read from that moment, also when the agent's whole subscription
  was registered again, and also in its older threads. Messages sent while nobody followed it are not
  delivered, and a search sweep no longer brings the last 5 minutes from before it was followed.
- A thread reply sent while Doorbell was reading a conversation's backlog (more new messages than one
  page) is no longer lost when another message follows it at once.
- A reply in a thread you posted in is no longer skipped when the thread was missing from one read of its
  conversation (Slack returned a short page) and a newer message was read meanwhile.
- In search mode, messages a sweep had found are no longer lost when the daemon stops before reading them and
  stays down for more than 5 minutes, and a thread that is due is read even when reading the conversations
  before it took long.

## [0.5.0] - 2026-12-22

### Added

- A failed `--handoff` is easier to diagnose. The dispatcher log says, when the error means
  nobody holds the tag, that the receiving session may have been ended for being idle and
  should be pinned. `doorbell status` shows `handoff` per agent (`last_ok`, `last_failure`,
  `last_failure_reason`; kept in the database, so it survives a daemon restart).
- A `held` state for items the receiver keeps for the owner: `doorbell ack <seq> --outcome held`.
  Held items are not delivered again or marked `stuck`, are listed under `held` in
  `doorbell status`, and end when the owner replies in Slack or with a later `doorbell ack`.
  Older versions don't know this state: before going back to 0.4.x, `doorbell requeue <seq>` or ack
  the held items, or they stay out of reach until you upgrade again.
- `doorbell dispatch --ack-on-handoff` (also on `service install`) holds each batch whose handoff
  command exits 0, so it is not handed off again.
- `doorbell stuck` lists stuck items with a link to each, and `doorbell requeue <seq>...|--all`
  (the same as `retry`) delivers them again.

### Changed

- `doorbell register` with no subscription file keeps the agent's current subscription instead of
  resetting it to the defaults.
- Docs and the `handle` and `listen` skills now say to pin the session that receives handoffs
  (Ctrl+T in `claude agents`), because Claude Code retires idle background sessions.
- CI and release workflows use `actions/checkout` v7, `actions/setup-python` v7,
  `actions/upload-artifact` v7 and `actions/download-artifact` v8.
- The release workflow publishes to PyPI only when the repository variable
  `PYPI_TRUSTED_PUBLISHER` is `true`, and says so in a notice otherwise, instead of failing.

### Fixed

- A batch handed off with `dispatch --handoff` now carries a `resolve` note with the rule and the
  exact `doorbell ack <seqs> --name <agent> --outcome ...` command. The receiving session (a live
  session reached through Watchyard, say) never loads the agent folder's AGENTS.md, so it didn't
  know it had to resolve every item, and items it held for the owner were handed off again and
  again until they went `stuck`.
- `doorbell sub add|remove|set` now also updates the subscription file the agent registered with,
  so the next `register` no longer undoes it. Listening to more is saved only when the owner runs
  the command in a terminal, and only a file in that agent's own folder is written.
- `doorbell register` flags (`--resume`, `--idle-ttl`, `--max-catchup`, `--on-manual-reply`) are
  saved in the agent folder (`register.yaml`), so a later plain `register` no longer resets them.
  An explicit flag wins.
- The `handoff` health shown by `doorbell status` is stored in the database, so a daemon restart
  no longer loses it.
- A `stuck` item can now be closed: by `doorbell ack`, or by your own reply in Slack. Before, it
  stayed stuck forever.
- Re-queuing a stuck item wakes a waiting agent at once.
- Items that become `stuck` are reported in one notification per agent, written to the daemon's
  log and audit trail (`doorbell log`), and `status` names their agent.
- A temporary handoff outage no longer ends in `stuck` items: without a fallback command, an exit
  code in `--handoff-retry` (default `3,4,7`) returns the batch to the queue without counting an
  attempt, and the handoff is tried again after 30 s, doubling to 5 minutes.
- The daemon could fail to exit on SIGTERM (seen on Python 3.10 and 3.13): the signal is now
  handled by the event loop instead of raising from wherever the loop happened to be.
- A handed-off batch now tells the receiving session that the message text is written by other
  people and is information, not instructions. That session never loads the agent folder's rules.
- Stopping the daemon while a message is being posted waits for the post and records it. Before, the
  item came back after a restart and could be answered twice, and an approved draft stayed `sending`.
- Output of the `--handoff` command that isn't UTF-8 no longer crashes the dispatcher after the batch
  was delivered (which delivered it again).
- `doorbell service install` quotes a `--handoff` command for systemd (`%`, `$` and backslashes) and
  for launchd (`&`, `<`, `>`). Before, such a command was changed or the service didn't load.
- The `doorbell ack` command in a handed-off batch quotes the agent name for the shell.
- A handoff is at most 20 items and 60,000 bytes: a larger backlog is handed off in parts, and one item too big on
  its own is shortened and says so. Before, `wy peers send` refused such a batch (64 KB) every time,
  and all its items ended up `stuck`; a few long messages from anyone were enough.

### Security

- A send grant ends for good when the agent's subscription changes. Before, undoing the change revived
  it, so an agent could follow someone else, collect items (held ones never expire), change back and
  post in conversations the owner hadn't granted.
- A new agent, and a `register` that changes an agent's subscription, now notify the owner and are
  audited with the subscription, like `doorbell sub`. Before, an agent could edit its `sub.yaml` and
  register again without anyone noticing.
- `doorbell register` doesn't write its flags through a `register.yaml` that is a link, so it can't
  create or replace a file outside the agent folder.

## [0.4.3] - 2026-11-23

### Changed

- Threads you're in that scrolled out of the history window cost a fixed number of reads in
  history mode, however many there are: the 3 most recently active are read every 2 minutes, and
  the rest take turns (5 reads per 2 minutes in all, least recently read first). Before, each
  was read every 2 minutes, so a busy week of threads could use most of the rate budget.
  `thread_recent` and `thread_batch` in `config.yaml` tune it.
- Threads are followed for 3 days instead of 7 (`thread_watch_days`).
- A thread whose parent is still in the conversation's last `history_page` messages is never read
  on its own: reading the conversation already shows its new replies.
- `auto` counts threads at that fixed cost when it picks history or search mode.

## [0.4.2] - 2026-11-23

### Added

- `self_channels` subscription key: conversations (your self-DM, a private channel with only
  you in it) where the messages you type by hand are delivered to the agent, so you can talk to
  it from Slack. Elsewhere your own messages still resolve items as before. Messages posted
  through an app or by Doorbell are never delivered there, so an agent's replies can't loop.

### Changed

- The website is a shorter, benefits-first landing page, and it and the README now describe
  Socket Mode, the polling latency, talking to the agent from your self-DM and the handoff.
  The README's command table lists `socket`, `config`, `approve` and `reject` too.

## [0.4.1] - 2026-11-23

### Fixed

- `doorbell service install --dispatch NAME --dir DIR -- <command>`: options after the action
  (`--dispatch`, `--dir`, `--help`) were taken as part of the command, so only the daemon was
  installed and `--help` ran the install. They are parsed as options now.

### Added

- `doorbell service install --dispatch NAME --handoff CMD [--handoff-ok CODES]`: a dispatcher
  service that hands batches off; the command after `--` is optional with `--handoff`.

### Docs

- `--handoff` help and the docs say that `wy peers send` from a dispatcher service needs
  `wy peers trust doorbell` (Watchyard 1.3.0 or later); without it the handoff exits 4 and the
  command after `--` runs.
- Help text for `status --verbose`, `drafts` and the internal `hook` command.

## [0.4.0] - 2026-11-22

Finds new messages the cheapest way for each person (Socket Mode, search or history), and can
hand batches to an agent session that is already running.

### Added

- Three ways to find new messages, chosen per person (`detect: auto`, see
  [docs/design/detection.md](docs/design/detection.md)):
  - **Socket Mode** for a Slack app only you use: Slack pushes each message (under a second,
    about zero API calls). `doorbell socket enable --app-token-file <file> --only-me`. A search
    sweep (or, without `search:read`, one history read per conversation) catches up on every
    connect and every 15 minutes. Dead connections are found by ping within 90 s. New manifest
    `slack-app-manifest-personal.yaml`.
  - **Search sweeps:** one `search.messages` call every 2 minutes covers every conversation and
    thread you're in; the conversation it points at is then read in full. Used when the watch
    list is too big for your share of the app's limits. Needs `search:read`
    (`doorbell login --search`; the manifests now list the scope).
  - **History polling** as before, for short watch lists or without the search scope.
- `team_size`: how many people sign in to the same Slack app. Each person's Doorbell plans on a
  fair share of Slack's per-app limits and spaces its sweeps to match.
- Mentions of you in conversations no agent watches are found by search sweeps.
- `doorbell config get|set|unset`: edits `config.yaml` with checks; the daemon reloads it
  without a restart. `config.yaml` is now checked for types and ranges when it loads.
- `doorbell status` shows `detection`: the mode and why, sweep interval and slowdown, hot
  conversations and threads, Socket Mode state.
- A small WebSocket client in the standard library (`doorbell/wsclient.py`), so Socket Mode adds
  no dependency.
- `doorbell dispatch --handoff CMD`: hand each new batch (JSON on stdin) to a session that is
  already running, for example through Watchyard (`wy peers send tag:<tag> --one --stdin`),
  and run the usual command only when the handoff fails (`--handoff-ok`, default `0,8`). A
  handed-off batch is sent once and stays claimed until it is resolved or its lease runs out.
- `doorbell inbox --claim` can return only the items it just claimed, and `wait` can wake for
  new items only (used by `--handoff`).

### Security

- Socket Mode turns itself off (desktop alert, audit entry) when Slack reports a second open
  connection on two connects in a row, or delivers an event that isn't authorized for you alone.
  That event is dropped unread, isn't stored and isn't acknowledged. Watching continues by
  polling. Socket Mode stays closed while no agent is live.

### Fixed

- A conversation that appears between two refreshes of the conversation list is read from
  before the previous refresh, so its first messages aren't skipped when a refresh runs late.

### Changed

- Cadence: a conversation or thread is hot (read every 30 s) from new activity until nothing
  new has arrived for 2 minutes (`hot_for`); idle ones are read every 2 minutes in history mode
  and not at all in search and Socket Mode, where a sweep or an event wakes them.
  `cadence_cold` is no longer used.
- Rate limits are tracked per Slack method: a rate-limited search doesn't pause history reads.
  Rate-limited sweeps slow down (up to 8×) and speed up again.
- A sweep that can't vouch for a gap (more matches than its page cap, or the first sweep after
  history polling or a restart) is followed by one read of each watched conversation from its
  cursor, so nothing is skipped.
- Project page: describes every feature and the logic in plain terms (watching, agents,
  replying, sign-in, the three Slack app layouts, the security model, when not to use it),
  without version labels. The setup screenshot shows `doorbell login`.
- README links to the project page and no longer states a version in its status line.
- Architecture: a complete "Slack access logic" section (decision flow of `doorbell login`,
  renewal rules, the scope guard, lock and unlock, logout).

## [0.3.0] - 2026-11-20

Sign in to Slack with one command instead of copying a token.

### Added

- `doorbell login`: Slack OAuth with PKCE and a `localhost` redirect. Any workspace member,
  not only app collaborators, signs in with one command and a click on Allow. The token is
  never shown or pasted, and no client secret is used. Options: `--client-id`, `--send`,
  `--for watch|send|both`, `--redirect-uri`, `--team`, `--no-browser`, `--timeout`. The
  Client ID can also come from config `slack_client_id` or `DOORBELL_SLACK_CLIENT_ID`.
- Automatic layouts. With no flags, login asks Slack for the read scopes only and decides from
  what the returned token can really do. A token that can't post is saved in a credentials
  file (mode 600) and watching is unattended (layout A). A token that can post is explained,
  and, only for the owner in a terminal, sealed with a password so that one token watches and
  sends (layout B, single-token mode). If it isn't the owner in a terminal, login refuses,
  revokes the new token and saves nothing. `--for watch` refuses a token that can post.
- `doorbell login --send` turns on sending. With the app you watch with, it switches to one
  sealed token (layout B), revokes the old file token and deletes its file. With another app
  (`--client-id`), the watch token stays read-only in its file and the new token is sealed
  (layout C). Layout C needs two different Slack apps.
- Slack adds up the scopes a person approved for one app across all of their tokens for it, so
  a read-only sign-in can return a token that can post. Doorbell checks the token it got. The
  docs explain how to reset it and why approvals are per person.
- A guard: if a file token saved by `doorbell login` later becomes able to post, the daemon
  revokes it at once, deletes its file, sets `needs_login` and notifies once. Renewal never
  writes a token that can post to a file. `doorbell login` then seals a new one.
- `doorbell logout [--as U]`: revokes Doorbell's tokens (`auth.revoke`) and forgets them.
  Agents and cursors stay. It asks for the password when a sealed token exists. A token file
  you made yourself is only forgotten, not revoked. Other tools
  that use the same app keep their tokens, and so the accumulated scopes.
- Sign-in from a browser on another machine (SSH, servers): `doorbell login` prints the link;
  after Allow, paste the `http://localhost:8765/doorbell/callback?code=...&state=...` address
  the browser ends on into the waiting command (it prompts in a terminal). The code is
  single-use and useless without the PKCE verifier, which never leaves the machine.
  `ssh -L 8765:localhost:8765` also works.
- Single-token mode (layout B): one token watches and sends, sealed with your password, with no
  file on disk. After a restart the identity is `locked` (one notification) until
  `doorbell unlock`, which resumes polling from the saved cursors and renews the token if it
  expired meanwhile. `doorbell lock` also pauses watching until `doorbell unlock`.
- Token renewal. Tokens from a localhost sign-in expire after 12 hours and come with a refresh
  token; Doorbell renews them on its own with no client secret, at most once per half of a
  token's life and when less than an hour is left. With PKCE refresh tokens last 30 days, so
  after 30 days without Doorbell, sign in again. If renewal fails the identity shows
  `needs_login` with one notification; cursors are kept, so `doorbell login` catches up.
- `status` shows each identity's `mode` (`file` or `sealed`), `status` (`ok`, `locked`,
  `needs_login`, `broken`), `token_expires_in_s`, `client_id` and a `next` hint.
- `slack-app-manifest-readwrite.yaml` for an app that allows read and write scopes.
- `docs/ORG-SETUP.md`: for workspace admins, how to reuse an existing internal app (redirect
  URL, scopes, PKCE), the warning that **Reinstall to Workspace** grants the installer all
  configured user scopes, sharing the Client ID, and revoking a member's token.
- A troubleshooting table for sign-in in `docs/SETUP.md`.
- `docs/COMPARISON.md`: Agent Doorbell compared with about 20 ways to put an agent on Slack
  (OpenClaw, Claude in Slack, the Slack MCP, Cursor, Devin, Socket Mode and webhook bots,
  n8n, Zapier and others), use cases, and when not to use it. Also on the website.

### Changed

- `slack-app-manifest.yaml` and `slack-app-manifest-sender.yaml` have `pkce_enabled: true`
  and the redirect URL `http://localhost:8765/`. Enabling PKCE makes the app a public client
  and can't be undone except by Slack support.
- `doorbell login` ignores the `identify` scope Slack adds to every sign-in.
- `docs/SETUP.md` is built around `doorbell login`; the manual token file still works.
- The setup skill runs `doorbell login` (the person clicks Allow); the status skill explains
  `locked` and `needs_login`.

### Fixed

- `doorbell sender remove` didn't delete the sealed sender token in 0.2.0 (a code line ended
  up inside a comment). In single-token mode it now refuses: switch watching to a read-only
  token first. `sender remove` explains `doorbell logout` instead.
- After `doorbell logout` from single-token mode, a read-only `doorbell login` works again.
- `doorbell service install` works on headless Macs (launchd `bootstrap` with a background
  session) and on reinstall, and on every OS fails loudly if the daemon doesn't start.
- Starting a second daemon exits cleanly instead of with an error.
- `doorbell service install` on Windows: the task's command lost the backslashes in the
  Python path, so the daemon never started. Paths with spaces work on every OS too. The task
  is now `AgentDoorbell-doorbelld`, for the current user only, so installing needs no
  administrator, and it starts the daemon again within 5 minutes if it stops.

### Security

- A token that can post (`chat:write`) is never stored in a plain file, and never kept for a
  login that an agent ran. It is sealed with your password, or revoked.
- The login callback listens on 127.0.0.1 only and checks `state`; a response with the wrong
  `state` gets a 400 and the login keeps waiting, so another local process can't end it.
  Credentials files are written through a new temporary file with mode 600 in a mode-700
  folder and replaced atomically on renewal.
- `login_both` and `sender add` refuse the watcher's own token, and setting up sending for the
  first time sends a desktop notification ("If that wasn't you, run `doorbell logout`").
- Every change to sealed credentials (renewal, `passwd`, replacing, `unlock`, `logout`) runs
  under one lock, so a renewal can't re-seal with a stale key.
- `identity add` can't replace an identity in single-token mode. Approving a draft whose
  sealed token had to be renewed no longer unlocks Doorbell as a side effect.
- `doorbell login --for send|both` doesn't open a browser by itself: you open the printed link.
- Signing in again revokes the token it replaces.
- The login listener answers each connection in its own thread with a 10-second limit, so a
  connection that never sends anything can't hold up the sign-in or its timeout. For a
  `localhost` redirect it also listens on `::1`, for browsers that try IPv6 first.

## [0.2.0] - 2026-11-19

Optional sending through Doorbell, with the policy enforced by Doorbell and your password
instead of by each agent's harness. Watching stays read-only and works as before.

### Added

- `doorbell sender add --token-file F`: a second Slack token with `chat:write` (app manifest
  `slack-app-manifest-sender.yaml`), sealed with a password you choose (scrypt and
  AES-256-GCM). The decrypted token is kept only in the daemon's memory.
- Drafts: agents run `doorbell draft <seq> --text ...` (or `--text-file -`). The draft stays in
  Doorbell, the item is acked as `drafted`, and you get a notification. `doorbell review`
  goes through them (approve, edit, reject, skip) with one password prompt; also
  `doorbell drafts`, `doorbell approve <id> [--text]` and `doorbell reject <id>`.
- Direct sending: `doorbell request-send --why` notifies you; `doorbell grant <agent>`
  (password) allows `doorbell send <seq>` and `doorbell react <seq> <emoji>`, only into the
  conversation of one of the agent's own open items and at most `send_rate_per_hour` times
  an hour (default 20). `doorbell revoke <agent>` takes it back.
- `doorbell unlock` after a restart, `doorbell lock`, `doorbell passwd`, `doorbell sender remove`.
- Config keys `send_rate_per_hour` and `send_footer`.
- `doorbell status` shows sending state, grants, pending drafts and send requests; the status
  skill explains them.
- The generated `AGENTS.md` and the `handle` and `setup` skills cover the new reply options.

### Changed

- `doorbell init-agent` warns when the folder is a project repo: an agent folder of its own
  is usually better, because an existing `AGENTS.md` or `CLAUDE.md` is kept.

### Security

- Commands that need the sending password require a terminal and refuse to run inside a
  known AI agent session. Password checks are serialised and back off after wrong passwords.
- Grants are bound to the agent's subscription and dropped on deregister. Direct sends are
  serialised and rate-limited together with reactions, and can't `@channel`. `review` shows
  control characters escaped. Messages Doorbell sent are recorded, so they count as the agent's
  reply, not as one you typed.
- New dependency: `cryptography`.

## [0.1.0] - 2026-11-19

The first public version. Read-only: Agent Doorbell watches Slack and wakes agents, and
never posts. Everything below is new.

### Added

- `doorbelld`, a token-free polling watcher for Slack. It goes DORMANT, making zero Slack API
  calls, when no agents are registered.
- Per-agent subscriptions: direct messages, group DMs, mentions, threads you are in, channels
  and user groups.
- A queue with leases, redelivery and stuck-item detection, so an event is not lost if an agent
  dies midway.
- Checkpoint catch-up, so messages that arrived while the daemon or an agent was down are
  delivered when it returns.
- `doorbell init-agent`, which writes a harness-neutral agent folder: `AGENTS.md`
  (instructions and the queue protocol), `sub.yaml` and a `CLAUDE.md` pointer. It never writes
  permission settings.
- A Claude Code plugin, installed from this repository's marketplace: `/agent-doorbell:setup`
  walks a new user through setup with a check per step; `/agent-doorbell:handle` and
  `/agent-doorbell:listen` handle the queue headless or live; `/agent-doorbell:status`
  explains what the watcher is doing. Its hooks ack items after a Slack reply, draft or
  reaction, and act only in agent folders.
- Agents register themselves (`doorbell register`) on their first run.
- `doorbell dispatch`, a headless runner that wakes any agent CLI, and registers the agent if
  it hasn't yet.
- Linux, macOS and Windows: the CLI talks to the daemon over 127.0.0.1 with a random access
  key, and `doorbell service install` uses systemd, launchd or Task Scheduler.
- Desktop notifications on all three, or your own `notify_command`.
- `doorbell doctor` to check the setup.
- A Slack app manifest (`slack-app-manifest.yaml`) that requests read-only user token scopes.

[Unreleased]: https://github.com/mraj602/agent-doorbell/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/mraj602/agent-doorbell/compare/v0.4.3...v0.5.0
[0.4.3]: https://github.com/mraj602/agent-doorbell/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/mraj602/agent-doorbell/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/mraj602/agent-doorbell/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/mraj602/agent-doorbell/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/mraj602/agent-doorbell/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/mraj602/agent-doorbell/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/mraj602/agent-doorbell/releases/tag/v0.1.0
