import json
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from backend.health import liveness, readiness


class HealthEndpointTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_liveness_always_returns_200(self):
        response = liveness(self.factory.get("/health/live/"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), {"status": "ok"})

    @patch("backend.health.connection")
    def test_readiness_returns_200_when_db_ok(self, connection):
        response = readiness(self.factory.get("/health/ready/"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), {"status": "ok"})
        connection.cursor.assert_called_once()

    @patch("backend.health.connection")
    def test_readiness_returns_503_when_db_down(self, connection):
        connection.cursor.side_effect = Exception("db down")
        response = readiness(self.factory.get("/health/ready/"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.content), {"status": "unavailable"})
