"""Заглушка мережі для тестів: urllib.request.urlopen віддає заготовлені відповіді; time.sleep не чекає."""
import io, json, urllib.error
from unittest import mock


class FakeResp:
    def __init__(self, body):
        self._b = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode("utf-8")

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(url, code, body=""):
    return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(body.encode("utf-8")))


def account_body(used=0, limit=250, plan="free", active=True):
    """Відповідь OddsPapi /v4/account у фактичній формі: subscriptions[].is_active / request_limit / request_count."""
    return {"subscriptions": [{"is_active": active, "request_limit": limit, "request_count": used, "plan": plan,
                               "bookmakers": {"superbet.pl": {"has_live_odds": False}, "pinnacle": {"has_live_odds": False}}}]}


class FakeNet:
    """handler(url, data, headers) -> тіло (str/bytes/obj) або викидає виняток. Усі виклики лишаються в self.calls.
    Безкоштовний OddsPapi /v4/account (звірка квоти перед платними запитами) за замовчуванням відповідає щедрою квотою й пишеться
    окремо в self.account_calls, щоб не змінювати підрахунок викликів у старих тестах. account=None: /v4/account іде в handler, як усе інше."""

    def __init__(self, handler, account=(0, 250)):
        self.handler = handler
        self.account = account
        self.calls = []
        self.account_calls = []
        self._ps = []

    def __call__(self, req, timeout=None):
        url = getattr(req, "full_url", req)
        data = getattr(req, "data", None)
        headers = dict(req.header_items()) if hasattr(req, "header_items") else dict(getattr(req, "headers", {}) or {})
        if self.account is not None and "/v4/account?" in str(url):
            self.account_calls.append(url)
            return FakeResp(account_body(*self.account))
        self.calls.append((url, data, headers))
        return FakeResp(self.handler(url, data, headers))

    def __enter__(self):
        for p in (mock.patch("urllib.request.urlopen", self), mock.patch("time.sleep", lambda s: None)):
            p.start()
            self._ps.append(p)
        return self

    def __exit__(self, *a):
        for p in self._ps:
            p.stop()
        self._ps.clear()
