"""Files in an agent folder that the CLI keeps up to date (the daemon never writes there)."""
import os
import re
import tempfile

import yaml

from . import config


OPTIONS_FILE = "register.yaml"
OPTION_KEYS = ("resume", "idle_ttl", "max_catchup", "on_manual_reply")


def read_marker(path):
    """The agent name in a `.doorbell-agent` file. UTF-8, with or without the byte order mark that
    Windows editors add."""
    with open(path, encoding="utf-8-sig") as f:
        return f.read().strip()


def is_agent_folder(path, name):
    marker = os.path.join(path, ".doorbell-agent")
    if os.path.exists(marker):
        return read_marker(marker) == name
    return os.path.exists(os.path.join(path, "sub.yaml"))


def load_options(path):
    """The `register` flags saved in an agent folder."""
    file = os.path.join(path, OPTIONS_FILE)
    if not os.path.exists(file):
        return {}
    with open(file, encoding="utf-8") as f:
        saved = yaml.safe_load(f) or {}
    if not isinstance(saved, dict) or set(saved) - set(OPTION_KEYS):
        raise ValueError(f"{file}: expected only the keys {', '.join(OPTION_KEYS)}")
    return saved


def save_options(path, options):
    if os.path.islink(os.path.join(path, OPTIONS_FILE)):
        raise ValueError(f"{OPTIONS_FILE} is a link; only a file in the agent folder is written")
    write_atomic(os.path.join(path, OPTIONS_FILE),
                 "# `doorbell register` flags, kept so a plain `register` repeats them.\n"
                 + yaml.safe_dump(options, sort_keys=False))


def load_sub(path):
    """A subscription file as a dict; an empty file is an empty subscription."""
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def write_atomic(path, text):
    path = os.path.realpath(path)   # keep a symlinked file a symlink
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".doorbell.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def comment_of(line):
    """The trailing comment of a YAML line with the spaces before it, or ""."""
    quote = None
    for i, c in enumerate(line):
        if quote:
            quote = None if c == quote else quote
        elif c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[len(line[:i].rstrip()):]
    return ""


def set_key(text, key, value):
    """The YAML `text` with top-level `key` set to `value`, keeping the other lines and comments."""
    new = yaml.safe_dump(value, default_flow_style=True, width=1000, allow_unicode=True).strip()
    new = new.removesuffix("\n...")
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not re.match(rf"{re.escape(key)}\s*:(\s|$)", line):
            continue
        end = i + 1
        while end < len(lines) and lines[end].startswith((" ", "\t", "-")):   # a block-style value
            end += 1
        lines[i:end] = [f"{key}: {new}" + comment_of(line)]
        break
    else:
        lines.append(f"{key}: {new}")
    return "\n".join(lines) + "\n"


# What a key means when the subscription file leaves it out (lists: empty).
SCALAR_DEFAULTS = {"dms": "followed", "group_dms": False, "mentions_of_me": True, "threads_im_in": True}
DMS = ("none", "followed", "all")   # narrowest first


def narrowed(key, saved, new):
    """`new` limited to what `saved` already lets the agent hear."""
    if key not in SCALAR_DEFAULTS:
        return [v for v in saved or [] if v in (new or [])]
    if key == "dms":
        return min(saved, new, key=DMS.index)
    return bool(saved) and bool(new)


def save_sub(path, sub, key, name, owner=False):
    """Write one changed subscription key back to the file `register` reads, so the next
    `register` keeps the change. Only the owner can widen what is saved; for anyone else (an agent
    that a message may have fooled) only the narrowing part is kept. Returns whether the file now
    says what the daemon does."""
    # The path comes from an earlier `register --sub`, which an agent can run, and may be a link:
    # only ever write a YAML file in this agent's own folder, and never one of Doorbell's own.
    real = os.path.realpath(path)
    if not real.endswith((".yaml", ".yml")) or real.startswith(os.path.realpath(config.HOME) + os.sep):
        raise ValueError("only a .yaml file outside Doorbell's state folder is rewritten")
    where = os.path.dirname(real)
    marked = os.path.exists(os.path.join(where, ".doorbell-agent"))
    if not is_agent_folder(where, name) or (not marked and os.path.basename(real) != "sub.yaml"):
        raise ValueError(f"it is not in the folder of agent {name}")
    with open(real, encoding="utf-8") as f:
        text = f.read()
    current = yaml.safe_load(text) or {}
    value = sub[key]
    if not owner:
        saved = current.get(key, SCALAR_DEFAULTS.get(key))
        value = narrowed(key, saved, sub[key])
        complete = value == (bool(sub[key]) if isinstance(value, bool) else sub[key])
        if value == (saved or [] if isinstance(value, list) else saved):
            return complete   # nothing to narrow
    want = {**current, key: value}
    edited = set_key(text, key, value)
    try:
        ok = yaml.safe_load(edited) == want
    except yaml.YAMLError:
        ok = False
    if not ok:   # a layout the line edit can't handle: rewrite the file
        edited = yaml.safe_dump(want, sort_keys=False, allow_unicode=True)
    write_atomic(real, edited)
    return owner or complete
