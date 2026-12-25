"""A draft whose editor failed must not be approved as edited."""
import sys

import pytest

from doorbell import owner


@pytest.mark.parametrize("editor", [f'"{sys.executable}" -c "raise SystemExit(1)"', "no-such-editor-here", '"open quote'])
def test_a_failed_editor_sends_nothing_and_asks_again(monkeypatch, capsys, editor):
    calls = []

    def call(op, **req):
        calls.append(op)
        return {"drafts": [{"id": 1, "agent": "a", "to": "to Al", "text": "hi", "replying_to": []}]}
    answers = iter(["e", "s"])
    monkeypatch.setenv("VISUAL", editor)
    monkeypatch.setattr(owner, "require_owner", lambda what: None)
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(owner.getpass, "getpass", lambda prompt: pytest.fail("asked for the password"))
    owner.review(call)
    assert calls == ["drafts"] and "Nothing sent." in capsys.readouterr().out
    assert next(answers, None) is None   # asked again after the failure
