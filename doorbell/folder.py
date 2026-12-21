"""Files in an agent folder that the CLI keeps up to date (the daemon never writes there)."""
import os
import re
import tempfile

import yaml

from . import config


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


def save_sub(path, sub, key):
    """Write one changed subscription key back to the file `register` reads, so the next
    `register` keeps the change."""
    # The path comes from an earlier `register --sub`, which an agent can run: only ever write a
    # YAML file, and never one of Doorbell's own.
    real = os.path.realpath(path)
    if not real.endswith((".yaml", ".yml")) or real.startswith(os.path.realpath(config.HOME) + os.sep):
        raise ValueError("only a .yaml file outside Doorbell's state folder is rewritten")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    want = {**(yaml.safe_load(text) or {}), key: sub[key]}
    edited = set_key(text, key, sub[key])
    try:
        ok = yaml.safe_load(edited) == want
    except yaml.YAMLError:
        ok = False
    if not ok:   # a layout the line edit can't handle: rewrite the file
        edited = yaml.safe_dump(want, sort_keys=False, allow_unicode=True)
    write_atomic(path, edited)
