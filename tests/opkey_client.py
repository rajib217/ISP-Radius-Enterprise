"""Test client that behaves like a browser for the money forms: every real form carries a fresh signed request key (hidden field
`op_key`, made by csrf_input()), so a POST from this client gets one too unless the test says otherwise.

  client.post(url, data={...})                 -> a fresh key is added (a new form was opened)
  client.post(url, data={...}, op_key="TOKEN") -> this exact key is sent (the same form sent again)
  client.post(url, data={...}, op_key=False)   -> no key at all (a request that did not come from a form)
"""
import secrets

from flask.testing import FlaskClient
from itsdangerous import URLSafeTimedSerializer

SALT = "op-key"


def token_for(secret, identity, epoch, key=None):
    return URLSafeTimedSerializer(secret, salt=SALT).dumps({"k": key or secrets.token_hex(16), "u": identity, "e": epoch})


class OpKeyClient(FlaskClient):
    def open(self, *args, **kwargs):
        mode = kwargs.pop("op_key", None)
        data = kwargs.get("data")
        if (kwargs.get("method", "GET").upper() == "POST" or (args and getattr(args[0], "method", "") == "POST")) and isinstance(data, dict) \
                and mode is not False and "op_key" not in data:
            if mode:
                token = mode
            else:
                with self.session_transaction() as s:
                    identity = "u%s" % s["uid"] if s.get("uid") else ("c%s" % s["cid"] if s.get("cid") else "")
                    epoch = s.get("ep", "")
                token = token_for(self.application.secret_key, identity, epoch)
            kwargs["data"] = dict(data, op_key=token)
        return super().open(*args, **kwargs)

    def post(self, *args, **kwargs):
        kwargs.setdefault("method", "POST")
        return self.open(*args, **kwargs)
