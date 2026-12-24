"""`doorbell sender remove` forgets the sender everywhere, memory included."""
import json
import time

from test_login import BOTH, PW, READ, WRITE_ONLY, get_creds, new_app, write_creds


def refreshes(e, since):
    return [c for c in e.mock.calls if c["method"] == "oauth.v2.access" and c["t"] > since
            and c["params"].get("grant_type") == "refresh_token"]


def test_a_removed_sender_is_not_renewed(make_env):
    e = make_env()
    cid, _, redirect = new_app(e, BOTH, rotate=True, expires_in=8)
    e.call("identity_add", token_file=str(write_creds(e, get_creds(e, cid, READ, redirect))))
    sender = get_creds(e, cid, WRITE_ONLY, redirect)
    e.call("sender_add", token_json=json.dumps(sender), password=PW)
    removed_at = time.time()
    e.call("sender_remove", password=PW)
    time.sleep(7)   # past the point where the removed token was due for renewal
    assert not [c for c in refreshes(e, removed_at) if c["params"]["refresh_token"] == sender["refresh_token"]]
