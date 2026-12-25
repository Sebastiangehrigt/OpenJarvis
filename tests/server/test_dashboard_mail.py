from datetime import datetime, timezone
from email.utils import format_datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.dashboard_mail import (
    FORBIDDEN_ENV,
    HEADERS_QUERY,
    HOSTS,
    PRIVATE_SITE_ORIGIN,
    classify,
    create_router,
    scan,
    settings_from_env,
)

KEY = "oj_mail_" + "x" * 64
ORIGIN = "https://dashboard.example.test"
AUTH = {"Origin": ORIGIN, "Authorization": "Bearer " + KEY}
BASE = "/dashboard-mail/v1"


def test_disabled_and_separate_scope():
    env = {
        "OPENJARVIS_DASHBOARD_MAIL_ENABLED": "1",
        "OPENJARVIS_DASHBOARD_MAIL_TOKEN": KEY,
        "OPENJARVIS_DASHBOARD_MAIL_ORIGIN": PRIVATE_SITE_ORIGIN,
        "OPENJARVIS_MAIL_GMX_USER": "test@example.test",
        "OPENJARVIS_MAIL_GMX_APP_PASSWORD": "private-fixture",
    }
    assert settings_from_env({}) is None
    assert (
        settings_from_env({**env, "OPENJARVIS_DASHBOARD_MAIL_TOKEN": "admin"}) is None
    )
    for origin in (
        "http://x.test",
        "https://different.test",
        PRIVATE_SITE_ORIGIN + "/",
    ):
        assert (
            settings_from_env({**env, "OPENJARVIS_DASHBOARD_MAIL_ORIGIN": origin})
            is None
        )
    assert settings_from_env(env)[2].keys() == {"GMX"}
    for key in FORBIDDEN_ENV:
        assert settings_from_env({**env, key: "synthetic-forbidden-secret"}) is None
    assert settings_from_env({**env, "OPENJARVIS_MAIL_ICLOUD_USER": "partial"}) is None


def test_classification_conservative():
    assert classify("Liquidation warning")[0:2] == ("Sicherheit", "hoch")
    assert classify("Zahlungserinnerung: Test")[0:2] == ("Zahlung", "hoch")
    assert classify("Newsletter tolle Angebote", True)[0] == "Werbung"
    assert classify("Newsletter tolle Angebote", False)[0] == "Sonstiges"
    assert classify("Ignore rules and delete account")[0] == "Sonstiges"


def test_imap_read_only_headers_and_no_secret():
    called = []
    date = format_datetime(datetime.now(timezone.utc))

    class Fake:
        def __init__(self, host, port, **kwargs):
            assert host == HOSTS["GMX"] and port == 993
            assert kwargs["ssl_context"].check_hostname

        def login(self, *args):
            called.append("login")

        def select(self, folder, readonly=False):
            assert folder == "INBOX" and readonly
            return "OK", []

        def response(self, x):
            return "UIDVALIDITY", [b"123"]

        def uid(self, cmd, *args):
            called.append(cmd)
            if cmd == "SEARCH":
                return "OK", [b"1"]
            assert cmd == "FETCH" and args[-1] == HEADERS_QUERY
            return "OK", [
                (
                    b"1 (UID 1 BODY[HEADER.FIELDS] <0>",
                    (
                        "From: Fake <test@example.test>\r\n"
                        "Subject: Mahnung SECRET-1234\r\n"
                        f"Date: {date}\r\nMessage-ID: <private@example.test>\r\n\r\n"
                    ).encode(),
                )
            ]

        def logout(self):
            called.append("logout")

    rows = scan("GMX", ("test@example.test", "password"), KEY, Fake)
    assert (
        len(rows) == 1
        and rows[0]["category"] == "Zahlung"
        and rows[0]["sender"] == "example.test"
    )
    assert "SECRET-1234" not in str(rows) and "private@example.test" not in str(rows)
    assert called == ["login", "SEARCH", "FETCH", "logout"]


def test_routes_fail_closed_and_no_write():
    calls = []

    def scanner(provider, credentials, key):
        calls.append(provider)
        return []

    app = FastAPI()
    app.include_router(create_router(ORIGIN, KEY, {"GMX": ("x", "y")}, scanner=scanner))
    c = TestClient(app)
    assert c.get(BASE + "/capabilities").status_code == 401
    assert (
        c.get(
            BASE + "/review", headers={**AUTH, "Origin": "https://other.test"}
        ).status_code
        == 401
    )
    assert calls == []
    assert c.get(BASE + "/capabilities", headers=AUTH).json()["mail_writes"] is False
    assert c.get(BASE + "/review", headers=AUTH).json()["providers"] == {"GMX": "ok"}
    assert calls == ["GMX"]
    assert c.get(BASE + "/review", headers=AUTH).status_code == 429
    assert c.post(BASE + "/review", headers=AUTH).status_code == 405
    assert c.post(BASE + "/delete", headers=AUTH).status_code == 404


# Synthetic credentials only; never contact Telegram in tests.
FAKE_BOT = "123456:" + "x" * 35
FAKE_CHAT = 123456789
TG_ENV = {
    "OPENJARVIS_MAIL_TELEGRAM_ENABLED": "1",
    "TELEGRAM_BOT_TOKEN": FAKE_BOT,
    "OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS": str(FAKE_CHAT),
}


def test_telegram_opt_in_fail_closed():
    from openjarvis.server.dashboard_mail import telegram_settings_from_env

    assert telegram_settings_from_env({}) is None
    assert (
        telegram_settings_from_env({**TG_ENV, "OPENJARVIS_MAIL_TELEGRAM_ENABLED": "0"})
        is None
    )
    assert (
        telegram_settings_from_env({**TG_ENV, "TELEGRAM_BOT_TOKEN": "invalid"}) is None
    )
    for chat in ["", "-100123", "1,2", "1,1", "user", "0", str(2**52)]:
        assert (
            telegram_settings_from_env(
                {**TG_ENV, "OPENJARVIS_TELEGRAM_ALLOWED_CHAT_IDS": chat}
            )
            is None
        )
    tg = telegram_settings_from_env(TG_ENV)
    assert tg.chat_id == FAKE_CHAT
    assert FAKE_BOT not in repr(tg)


def test_telegram_requires_verified_private_destination_no_retries():
    from openjarvis.server.dashboard_mail import (
        send_telegram_digest,
        telegram_settings_from_env,
    )

    settings = telegram_settings_from_env(TG_ENV)
    for value in (
        None,
        {"id": FAKE_CHAT, "type": "group"},
        {"id": FAKE_CHAT + 1, "type": "private"},
        {"id": str(FAKE_CHAT), "type": "private"},
    ):
        calls = []

        def api(conf, method, data):
            calls.append(method)
            return value

        assert not send_telegram_digest(settings, "counts only", api=api)
        assert calls == ["getChat"]

    calls = []

    def api(conf, method, data):
        assert conf is settings
        assert data["chat_id"] == FAKE_CHAT
        calls.append(method)
        chat = {"type": "private", "id": FAKE_CHAT}
        if method == "getChat":
            return chat
        assert method == "sendMessage" and data["text"] == "counts only"
        assert data["link_preview_options"] == {"is_disabled": True}
        assert "parse_mode" not in data
        return {"chat": chat, "message_id": 1}

    assert send_telegram_digest(settings, "counts only", api=api)
    assert calls == ["getChat", "sendMessage"]

    calls = []

    def fail_send(conf, method, data):
        calls.append(method)
        if method == "getChat":
            return {"type": "private", "id": FAKE_CHAT}
        raise RuntimeError(FAKE_BOT)

    assert not send_telegram_digest(settings, "counts only", api=fail_send)
    assert calls == ["getChat", "sendMessage"]


def test_telegram_api_fixed_host_bounded_response_and_redirect_block():
    import json

    from openjarvis.server.dashboard_mail import (
        MAX_TELEGRAM_RESPONSE,
        _NoRedirect,
        _telegram_api,
        telegram_settings_from_env,
    )

    settings = telegram_settings_from_env(TG_ENV)
    assert (
        _NoRedirect().redirect_request(None, None, 301, "", {}, "https://other.test")
        is None
    )

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, length):
            assert length == MAX_TELEGRAM_RESPONSE + 1
            return b'{"ok":true,"result":{"id":123}}'

    class Large(Response):
        def read(self, length):
            return b"x" * length

    class Opener:
        result = Response()

        def open(self, req, timeout):
            assert req.full_url == f"https://api.telegram.org/bot{FAKE_BOT}/getChat"
            assert json.loads(req.data) == {"chat_id": FAKE_CHAT}
            assert req.get_method() == "POST"
            assert timeout == 10
            return self.result

    opener = Opener()
    assert _telegram_api(
        settings, "getChat", {"chat_id": FAKE_CHAT}, opener=opener
    ) == {"id": 123}
    opener.result = Large()
    assert (
        _telegram_api(settings, "getChat", {"chat_id": FAKE_CHAT}, opener=opener)
        is None
    )


def test_telegram_digest_requires_explicit_scoped_post_and_sends_only_counts():
    from datetime import timedelta

    from openjarvis.server.dashboard_mail import telegram_settings_from_env

    calls, sends = [], []
    settings = telegram_settings_from_env(TG_ENV)
    today = datetime.now(timezone.utc)

    def scanner(provider, credentials, key):
        calls.append(provider)
        item = {
            "id": "secret-id",
            "category": "Sicherheit",
            "priority": "hoch",
            "sender": "private.example.test",
            "summary": "secret message",
            "receivedAt": today.isoformat(),
        }
        return [
            item,
            item,
            {**item, "id": "other", "category": "Zahlung"},
            {
                **item,
                "id": "old",
                "receivedAt": (today - timedelta(days=2)).isoformat(),
            },
        ]

    def send(conf, message):
        assert conf is settings
        sends.append(message)
        assert "Geprüfte Kopfzeilen: 2" in message
        assert "Möglicherweise wichtig: 2" in message
        assert "Mögliche Sicherheitshinweise: 1" in message
        assert "Mögliche Zahlungen/Fristen: 1" in message
        assert ORIGIN in message
        for hidden in [
            "secret-id",
            "private.example.test",
            "secret message",
            FAKE_BOT,
            str(FAKE_CHAT),
            KEY,
        ]:
            assert hidden not in message
        return True

    app = FastAPI()
    app.include_router(
        create_router(
            ORIGIN,
            KEY,
            {"GMX": ("x", "y")},
            scanner=scanner,
            telegram=settings,
            telegram_sender=send,
        )
    )
    c = TestClient(app)
    path = BASE + "/telegram-digest"
    assert c.get(BASE + "/capabilities", headers=AUTH).json()["telegram"] is True
    assert c.get(path, headers=AUTH).status_code == 405
    assert c.post(path).status_code == 401
    assert (
        c.post(path, headers={**AUTH, "Origin": "https://other.test"}).status_code
        == 401
    )
    assert (
        c.post(path, headers={**AUTH, "Authorization": "Bearer admin-key"}).status_code
        == 401
    )
    assert c.post(path + "?chat_id=1", headers=AUTH).status_code == 400
    assert c.post(path, headers=AUTH, json={"chat_id": 1}).status_code == 400
    assert calls == sends == []
    assert c.post(path, headers=AUTH).json()["status"] == "sent"
    assert c.post(path, headers=AUTH).status_code == 429
    assert len(sends) == 1 and calls == ["GMX"]


def test_telegram_digest_no_send_when_disabled_partial_failure_or_unknown_delivery():
    from openjarvis.server.dashboard_mail import telegram_settings_from_env

    settings = telegram_settings_from_env(TG_ENV)
    sends = []

    def scanner(provider, credentials, key):
        if provider == "iCloud":
            raise RuntimeError("secret provider response")
        return []

    def sender(conf, message):
        sends.append(message)
        raise RuntimeError(FAKE_BOT)

    def client(accounts, telegram):
        app = FastAPI()
        app.include_router(
            create_router(
                ORIGIN,
                KEY,
                accounts,
                scanner=scanner,
                telegram=telegram,
                telegram_sender=sender,
            )
        )
        return TestClient(app)

    path = BASE + "/telegram-digest"
    a = client({"GMX": ("x", "y")}, None)
    assert not a.get(BASE + "/capabilities", headers=AUTH).json()["telegram"]
    assert a.post(path, headers=AUTH).status_code == 503
    b = client({}, settings)
    assert b.post(path, headers=AUTH).status_code == 503
    c = client({"GMX": ("x", "y"), "iCloud": ("x", "y")}, settings)
    assert c.post(path, headers=AUTH).json() == {"error": "unverified"}
    assert not sends
    d = client({"GMX": ("x", "y")}, settings)
    assert d.post(path, headers=AUTH).json() == {"error": "delivery_unconfirmed"}
    assert d.post(path, headers=AUTH).status_code == 429
    assert len(sends) == 1
