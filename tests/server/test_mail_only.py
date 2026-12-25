from datetime import datetime, timezone
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from openjarvis.server.dashboard_mail import PRIVATE_SITE_ORIGIN
from openjarvis.server.mail_only import create_app

KEY = "oj_mail_" + "x" * 64
MAIL_USER = "synthetic-private-mail@example.test"
MAIL_PASSWORD = "synthetic-app-specific-password"
ENV = {
    "OPENJARVIS_DASHBOARD_MAIL_ENABLED": "1",
    "OPENJARVIS_DASHBOARD_MAIL_ORIGIN": PRIVATE_SITE_ORIGIN,
    "OPENJARVIS_DASHBOARD_MAIL_TOKEN": KEY,
    "OPENJARVIS_MAIL_GMX_USER": MAIL_USER,
    "OPENJARVIS_MAIL_GMX_APP_PASSWORD": MAIL_PASSWORD,
}
AUTH = {"Origin": PRIVATE_SITE_ORIGIN, "Authorization": "Bearer " + KEY}
BASE = "/dashboard-mail/v1"


def test_isolated_default_disabled_and_non_disclosing_health():
    scanner = MagicMock()
    c = TestClient(create_app({}, scanner=scanner))
    response = c.get("/health")
    assert response.status_code == 204 and not response.content
    assert response.headers["cache-control"] == "no-store"
    assert c.get(BASE + "/capabilities", headers=AUTH).status_code == 404
    c = TestClient(create_app({**ENV, "RENDER_API_KEY": "synthetic-management-key"}))
    assert c.get(BASE + "/capabilities", headers=AUTH).status_code == 404
    c = TestClient(
        create_app({**ENV, "OPENJARVIS_DASHBOARD_MAIL_ORIGIN": "https://other.test"})
    )
    assert c.get(BASE + "/capabilities", headers=AUTH).status_code == 404
    scanner.assert_not_called()


def test_isolated_routes_are_only_mail_and_health_no_administration():
    scanner = MagicMock(return_value=[])
    app = create_app(ENV, scanner=scanner)
    assert {route.path for route in app.routes} == {
        "/health",
        BASE + "/capabilities",
        BASE + "/review",
        BASE + "/telegram-digest",
    }
    c = TestClient(app)
    for path in (
        "/",
        "/v1/models",
        "/v1/chat/completions",
        "/v1/agents",
        "/v1/admin",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/dashboard-inbox/v1/capabilities",
    ):
        assert c.get(path, headers=AUTH).status_code == 404
        assert c.post(path, headers=AUTH).status_code == 404
    for path in (
        BASE + "/send",
        BASE + "/delete",
        BASE + "/attachment",
        BASE + "/write",
        BASE + "/review/",
    ):
        assert c.post(path, headers=AUTH).status_code == 404
    assert c.get(BASE + "/capabilities").status_code == 401
    assert (
        c.get(
            BASE + "/capabilities",
            headers={**AUTH, "Authorization": "Bearer admin-key"},
        ).status_code
        == 401
    )
    assert c.get(BASE + "/capabilities", headers=AUTH).json() == {
        "protocol": 1,
        "providers": ["GMX"],
        "read_only": True,
        "headers_only": True,
        "mail_writes": False,
        "telegram": False,
    }
    assert c.post(BASE + "/telegram-digest", headers=AUTH).status_code == 503
    scanner.assert_not_called()


def test_isolated_strict_origin_cors_and_credential_free_response():
    def scanner(provider, credentials, key):
        assert (
            provider == "GMX"
            and credentials == (MAIL_USER, MAIL_PASSWORD)
            and key == KEY
        )
        return [
            {
                "id": "m_fake",
                "source": "GMX",
                "category": "Sonstiges",
                "priority": "normal",
                "summary": "Relevanz unklar.",
                "sender": "example.test",
                "receivedAt": datetime.now(timezone.utc).isoformat(),
                "due": None,
            }
        ]

    c = TestClient(create_app(ENV, scanner=scanner))
    path = BASE + "/review"
    preflight = c.options(
        path,
        headers={
            "Origin": PRIVATE_SITE_ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == PRIVATE_SITE_ORIGIN
    assert "access-control-allow-credentials" not in preflight.headers
    denied = c.options(
        path,
        headers={
            "Origin": "https://other.test",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert denied.status_code == 400
    assert "access-control-allow-origin" not in denied.headers
    denied = c.get(path, headers={**AUTH, "Origin": "https://other.test"})
    assert denied.status_code == 401
    assert "access-control-allow-origin" not in denied.headers
    response = c.get(path, headers=AUTH)
    assert response.status_code == 200 and len(response.json()["messages"]) == 1
    assert response.headers["access-control-allow-origin"] == PRIVATE_SITE_ORIGIN
    assert response.headers["cache-control"] == "no-store"
    for value in (KEY, MAIL_USER, MAIL_PASSWORD):
        assert value not in response.text and value not in str(response.headers)


def test_isolated_mail_settings_never_enable_routes_on_general_app(
    monkeypatch, tmp_path
):
    from openjarvis.core.config import JarvisConfig
    from openjarvis.server.app import create_app as create_general_app

    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("openjarvis.core.config.get_config_dir", lambda: tmp_path)
    config = JarvisConfig()
    config.analytics.enabled = False
    config.traces.enabled = False
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["mock"]
    app = create_general_app(
        engine, "mock", config=config, api_key="synthetic-general-key"
    )
    c = TestClient(app)
    assert c.get(BASE + "/capabilities", headers=AUTH).status_code == 404
    assert not any(route.path.startswith(BASE) for route in app.routes)
    assert c.get("/health").status_code == 200
    engine.generate.assert_not_called()
