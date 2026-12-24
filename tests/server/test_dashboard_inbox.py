import os
import tempfile
import unittest
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from openjarvis.server.dashboard_inbox import create_router, settings_from_env

ORIGIN = "https://dashboard.example.test"
TOKEN = "oj_inbox_" + "x" * 40
ADMIN = "fake-admin-key-for-test-only"
BASE = "/dashboard-inbox/v1"


class DashboardInboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "inbox.db"
        self.app = FastAPI()
        self.app.include_router(create_router(ORIGIN, TOKEN, self.db))
        self.app.add_middleware(
            CORSMiddleware,
            allow_origins=[ORIGIN],
            allow_headers=["Authorization", "Content-Type"],
            allow_methods=["GET", "POST", "DELETE"],
        )
        self.client = TestClient(self.app)
        self.h = {"Origin": ORIGIN, "Authorization": "Bearer " + TOKEN}
        self.payload = {
            "id": str(uuid.uuid4()),
            "title": "Test",
            "description": "Synthetic data only",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_feature_disabled_by_default(self):
        self.assertIsNone(settings_from_env(ADMIN, {}))

    def test_scope_and_origin(self):
        cfg = {
            "OPENJARVIS_DASHBOARD_INBOX_ENABLED": "1",
            "OPENJARVIS_DASHBOARD_INBOX_ORIGIN": ORIGIN,
            "OPENJARVIS_DASHBOARD_INBOX_TOKEN": TOKEN,
        }
        self.assertEqual(settings_from_env(ADMIN, cfg), (ORIGIN, TOKEN))
        self.assertIsNone(settings_from_env(TOKEN, cfg))
        self.assertIsNone(settings_from_env("", cfg))
        self.assertIsNone(
            settings_from_env(ADMIN, dict(cfg, OPENJARVIS_DASHBOARD_INBOX_ORIGIN="*"))
        )
        self.assertIsNone(
            settings_from_env(
                ADMIN, dict(cfg, OPENJARVIS_DASHBOARD_INBOX_TOKEN="short")
            )
        )

    def test_no_access_without_token(self):
        self.assertEqual(
            self.client.post(
                BASE + "/tasks", json=self.payload, headers={"Origin": ORIGIN}
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                BASE + "/tasks",
                json=self.payload,
                headers={
                    "Origin": "https://other.example.test",
                    "Authorization": "Bearer " + TOKEN,
                },
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                BASE + "/tasks",
                json=self.payload,
                headers={"Origin": ORIGIN, "Authorization": "Bearer " + ADMIN},
            ).status_code,
            401,
        )

    def test_queue_is_storage_only_and_idempotent(self):
        self.assertEqual(
            self.client.get(BASE + "/capabilities", headers=self.h).json(),
            {
                "protocol": 2,
                "ai_execution": False,
                "automatic_execution": False,
                "local_templates": ["checklist", "content_plan", "briefing"],
            },
        )
        a = self.client.post(BASE + "/tasks", json=self.payload, headers=self.h)
        self.assertEqual(a.status_code, 201)
        self.assertEqual(a.json()["status"], "queued_no_execution")
        b = self.client.post(BASE + "/tasks", json=self.payload, headers=self.h)
        self.assertEqual(b.status_code, 200)
        self.assertEqual(a.json(), b.json())
        c = self.client.post(
            BASE + "/tasks", json=dict(self.payload, title="Other"), headers=self.h
        )
        self.assertEqual(c.status_code, 409)
        receipt = self.client.get(BASE + "/tasks/" + self.payload["id"], headers=self.h)
        self.assertNotIn("title", receipt.json())
        self.assertNotIn("description", receipt.json())
        self.assertEqual(receipt.headers["cache-control"], "no-store")
        self.assertEqual(os.stat(self.db).st_mode & 0o777, 0o600)
        self.assertEqual(
            self.client.delete(
                BASE + "/tasks/" + self.payload["id"], headers=self.h
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                BASE + "/tasks/" + self.payload["id"], headers=self.h
            ).status_code,
            404,
        )

    def test_local_result_explicit_and_no_ai(self):
        task = self.payload["id"]
        self.assertEqual(
            self.client.post(
                BASE + "/tasks", json=self.payload, headers=self.h
            ).status_code,
            201,
        )
        self.assertNotIn(
            "result", self.client.get(BASE + "/tasks/" + task, headers=self.h).json()
        )
        path = BASE + "/tasks/" + task + "/prepare/checklist"
        self.assertEqual(self.client.post(path).status_code, 401)
        self.assertEqual(
            self.client.post(
                BASE + "/tasks/" + task + "/prepare/ai", headers=self.h
            ).status_code,
            400,
        )
        r = self.client.post(path, headers=self.h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "prepared_local")
        self.assertIn("keine KI-Anfrage", r.json()["result"]["text"])
        self.assertIn("Synthetic data only", r.json()["result"]["text"])
        self.assertEqual(self.client.post(path, headers=self.h).json(), r.json())
        self.assertEqual(
            self.client.get(BASE + "/tasks/" + task, headers=self.h).json(), r.json()
        )
        self.assertEqual(
            self.client.delete(BASE + "/tasks/" + task, headers=self.h).status_code, 200
        )
        self.assertEqual(
            self.client.get(BASE + "/tasks/" + task, headers=self.h).status_code, 404
        )

    def test_validate_input(self):
        self.assertEqual(
            self.client.post(
                BASE + "/tasks",
                json=dict(self.payload, description="x" * 1001),
                headers=self.h,
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                BASE + "/tasks", json=dict(self.payload, extra="x"), headers=self.h
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                BASE + "/tasks", json=dict(self.payload, id="../bad"), headers=self.h
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                BASE + "/tasks",
                json=dict(self.payload, description="x" * 9000),
                headers=self.h,
            ).status_code,
            413,
        )

    def test_cors_preflight(self):
        headers = {
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        }
        self.assertEqual(
            self.client.options(BASE + "/tasks", headers=headers).headers.get(
                "access-control-allow-origin"
            ),
            ORIGIN,
        )
        headers["Origin"] = "https://evil.example.test"
        self.assertIsNone(
            self.client.options(BASE + "/tasks", headers=headers).headers.get(
                "access-control-allow-origin"
            )
        )


if __name__ == "__main__":
    unittest.main()


def test_factory_scope_integration(monkeypatch, tmp_path):
    from unittest.mock import MagicMock

    from openjarvis.core.config import JarvisConfig
    from openjarvis.server.app import create_app

    monkeypatch.setenv("OPENJARVIS_DASHBOARD_INBOX_ENABLED", "1")
    monkeypatch.setenv("OPENJARVIS_DASHBOARD_INBOX_TOKEN", TOKEN)
    monkeypatch.setenv("OPENJARVIS_DASHBOARD_INBOX_ORIGIN", ORIGIN)
    monkeypatch.setattr("openjarvis.core.config.get_config_dir", lambda: tmp_path)
    cfg = JarvisConfig()
    cfg.analytics.enabled = False
    cfg.traces.enabled = False
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["mock"]
    client = TestClient(create_app(engine, "mock", config=cfg, api_key=ADMIN))
    headers = {"Origin": ORIGIN, "Authorization": "Bearer " + TOKEN}
    pre = client.options(
        BASE + "/tasks",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert (
        pre.status_code == 200 and pre.headers["access-control-allow-origin"] == ORIGIN
    )
    assert (
        client.get(BASE + "/capabilities", headers=headers).json()["ai_execution"]
        is False
    )
    assert client.get("/v1/models", headers=headers).status_code == 401
    assert (
        client.get(
            BASE + "/capabilities",
            headers={"Origin": ORIGIN, "Authorization": "Bearer " + ADMIN},
        ).status_code
        == 401
    )
    payload = {
        "id": str(uuid.uuid4()),
        "title": "Test only",
        "description": "Synthetic",
    }
    assert (
        client.post(BASE + "/tasks", headers=headers, json=payload).status_code == 201
    )
    assert (
        client.post(
            BASE + "/tasks/" + payload["id"] + "/prepare/briefing", headers=headers
        ).json()["status"]
        == "prepared_local"
    )
    assert client.get("/health").status_code == 200
    engine.generate.assert_not_called()
    engine.generate_stream.assert_not_called()
