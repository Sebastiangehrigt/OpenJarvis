"""Integration with the authenticated shortcut service, models mocked."""

import os
import unittest
from unittest.mock import Mock, patch

from openjarvis.channels.personal_team import spoken_team_command
from openjarvis.server.shortcut_routes import (
    ShortcutService,
    create_shortcut_router,
    hash_token,
)


class ShortcutTeamTests(unittest.TestCase):
    def setUp(self):
        self.ask = Mock(side_effect=AssertionError("Model must not be called"))
        self.service = ShortcutService(
            token_hashes=[], ask=self.ask, agent_per_day=0, per_minute=10
        )

    def test_explicit_voice_grammar(self):
        self.assertEqual(
            spoken_team_command("Jarvis, Team Aufgaben wichtig A, dann B."),
            "/team plan !hoch A;B",
        )
        self.assertEqual(
            spoken_team_command("Team Budget 2500 Euro Ausgaben 800 und 120,50."),
            "/team budget 2500;800;120,50",
        )
        self.assertEqual(spoken_team_command("Team Status."), "/team status")
        self.assertIsNone(spoken_team_command("Erinnere mich morgen an das Team"))

    @patch.dict(os.environ, {"OPENJARVIS_PERSONAL_TEAM": "1"})
    def test_team_uses_no_model_quota(self):
        reply = self.service.process("Team Budget 100 Ausgaben 10 und 20")
        self.assertIn("70,00 €", reply)
        self.assertNotIn("Agenten (", reply)
        self.ask.assert_not_called()
        self.assertIn("Tageslimit", self.service.process("Was ist KI?"))

    @patch.dict(os.environ, {"OPENJARVIS_PERSONAL_TEAM": "0"})
    def test_disabled_never_falls_through_to_model(self):
        self.assertIn("nicht freigegeben", self.service.process("Team Plan Test"))
        self.ask.assert_not_called()

    @patch.dict(os.environ, {"OPENJARVIS_PERSONAL_TEAM": "1"})
    def test_unknown_team_command_never_calls_model(self):
        self.assertIn("Unbekannter", self.service.process("Team Shell Test"))
        self.ask.assert_not_called()

    @patch.dict(os.environ, {"OPENJARVIS_PERSONAL_TEAM": "1"})
    def test_general_request_limit_still_applies(self):
        service = ShortcutService(token_hashes=[], ask=self.ask, per_minute=1)
        self.assertIn("bereit", service.process("Team Status"))
        self.assertIn("Limit", service.process("Team Plan A"))
        self.ask.assert_not_called()

    @patch.dict(os.environ, {"OPENJARVIS_PERSONAL_TEAM": "1"})
    def test_deduplication(self):
        first = self.service.process("Team Plan A", "request1")
        second = self.service.process("Team Plan B", "request1")
        self.assertEqual(first, second)
        self.ask.assert_not_called()


class ShortcutRouteTeamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import httpx
        from fastapi import FastAPI

        self.ask = Mock(side_effect=AssertionError("Model must not be called"))
        self.service = ShortcutService(
            token_hashes=[hash_token("test-only-token")], ask=self.ask,
            agent_per_day=0,
        )
        app = FastAPI()
        app.include_router(create_shortcut_router(self.service))
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)

    @patch.dict(os.environ, {"OPENJARVIS_PERSONAL_TEAM": "1"})
    async def test_token_required(self):
        response = await self.client.post(
            "/shortcut/ask", json={"text": "Team Plan Test"}
        )
        self.assertEqual(response.status_code, 401)
        self.ask.assert_not_called()

    @patch.dict(os.environ, {"OPENJARVIS_PERSONAL_TEAM": "1"})
    async def test_authenticated_team_request(self):
        response = await self.client.post(
            "/shortcut/ask",
            json={"text": "Team Budget 100 Ausgaben 20"},
            headers={"Authorization": "Bearer test-only-token"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("80,00 €", response.json()["reply"])
        self.ask.assert_not_called()

    @patch.dict(os.environ, {"OPENJARVIS_PERSONAL_TEAM": "0"})
    async def test_authenticated_but_team_disabled(self):
        response = await self.client.post(
            "/shortcut/ask",
            json={"text": "Team Status"},
            headers={"Authorization": "Bearer test-only-token"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("nicht freigegeben", response.json()["reply"])
        self.ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
