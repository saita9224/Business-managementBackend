import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.http import HttpResponse
from django.test import SimpleTestCase
from graphql import GraphQLError
import strawberry

from backend.extensions import GraphQLLoggingExtension
from backend.logging_context import (
    ContextFilter,
    JsonFormatter,
    RequestLoggingMiddleware,
    get_log_context,
    reset_log_context,
    set_log_context,
)


class LoggingContextAndFormatterTests(SimpleTestCase):
    def test_context_filter_uses_dash_fallbacks_when_unset(self):
        record = logging.LogRecord(
            name="backend.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="hello %s",
            args=("world",),
            exc_info=None,
        )
        ContextFilter().filter(record)

        self.assertEqual(record.request_id, "-")
        self.assertEqual(record.tenant_schema, "-")
        self.assertEqual(record.user_id, "-")
        self.assertEqual(record.client_ip, "-")

    def test_json_formatter_includes_context_extra_and_exception(self):
        tokens = set_log_context(
            request_id="req-123",
            tenant_schema="acme",
            user_id=42,
            client_ip="203.0.113.5",
        )
        try:
            try:
                raise RuntimeError("boom")
            except RuntimeError as exc:
                record = logging.LogRecord(
                    name="sync.mutations",
                    level=logging.ERROR,
                    pathname=__file__,
                    lineno=42,
                    msg="Sync failed",
                    args=(),
                    exc_info=(type(exc), exc, exc.__traceback__),
                )
            record.duration_ms = 12.5
            ContextFilter().filter(record)
            formatted = JsonFormatter().format(record)
        finally:
            reset_log_context(tokens)

        data = json.loads(formatted)
        self.assertEqual(data["level"], "ERROR")
        self.assertEqual(data["logger"], "sync.mutations")
        self.assertEqual(data["message"], "Sync failed")
        self.assertEqual(data["request_id"], "req-123")
        self.assertEqual(data["tenant_schema"], "acme")
        self.assertEqual(data["user_id"], "42")
        self.assertEqual(data["client_ip"], "203.0.113.5")
        self.assertEqual(data["duration_ms"], 12.5)
        self.assertIn("RuntimeError: boom", data["exception"])


class RequestLoggingMiddlewareTests(SimpleTestCase):
    @patch("backend.logging_context.connection")
    def test_middleware_sets_request_id_and_resets_context(self, connection):
        connection.schema_name = "demo_tenant"
        seen_during_request = {}

        def get_response(request):
            seen_during_request.update(get_log_context())
            return HttpResponse("ok", status=200)

        middleware = RequestLoggingMiddleware(get_response)
        request = SimpleNamespace(
            method="POST",
            path="/graphql/",
            headers={"X-Request-ID": "client-req-99"},
            META={"HTTP_X_FORWARDED_FOR": "198.51.100.10, 10.0.0.1"},
        )

        with self.assertLogs("backend.request", level="INFO") as cm:
            response = middleware(request)

        self.assertEqual(response["X-Request-ID"], "client-req-99")
        self.assertEqual(seen_during_request["request_id"], "client-req-99")
        self.assertEqual(seen_during_request["tenant_schema"], "demo_tenant")
        self.assertEqual(seen_during_request["client_ip"], "198.51.100.10")
        self.assertEqual(get_log_context()["request_id"], "-")
        self.assertIn("POST /graphql/ -> 200", cm.output[0])

    @patch("backend.logging_context.connection")
    def test_middleware_logs_500_as_error(self, connection):
        connection.schema_name = "public"
        middleware = RequestLoggingMiddleware(Mock(return_value=HttpResponse("err", status=500)))
        request = SimpleNamespace(
            method="GET",
            path="/api/fail",
            headers={},
            META={"REMOTE_ADDR": "127.0.0.1"},
        )

        with self.assertLogs("backend.request", level="ERROR") as cm:
            response = middleware(request)

        self.assertTrue(response["X-Request-ID"])
        self.assertIn("GET /api/fail -> 500", cm.output[0])


@strawberry.type
class _DummyQuery:
    @strawberry.field
    def ping(self) -> str:
        return "pong"

    @strawberry.field
    def expected_fail(self, secret_pin: str) -> str:
        raise GraphQLError("Invalid PIN")

    @strawberry.field
    def crash(self) -> str:
        raise ValueError("unexpected db failure")


_dummy_schema = strawberry.Schema(
    query=_DummyQuery,
    extensions=[GraphQLLoggingExtension],
)


class GraphQLLoggingExtensionTests(SimpleTestCase):
    @patch("backend.extensions._get_current_schema_name", return_value="acme")
    async def test_logs_successful_operation_with_user_and_tenant(self, _mock_schema):
        ctx = {"user": SimpleNamespace(id=7)}
        with self.assertLogs("backend.extensions", level="INFO") as cm:
            result = await _dummy_schema.execute(
                "query PingOp { ping }",
                context_value=ctx,
            )

        self.assertIsNone(result.errors)
        self.assertIn("GraphQL query PingOp completed in", cm.output[0])

    @patch("backend.extensions._get_current_schema_name", return_value="acme")
    async def test_logs_expected_graphql_error_as_warning_without_variables(self, _mock_schema):
        with self.assertLogs("backend.extensions", level="WARNING") as cm:
            result = await _dummy_schema.execute(
                "query FailOp($pin: String!) { expectedFail(secretPin: $pin) }",
                variable_values={"pin": "9999-super-secret"},
                context_value={},
            )

        self.assertIsNotNone(result.errors)
        joined = "\n".join(cm.output)
        self.assertIn("WARNING:backend.extensions", joined)
        self.assertIn("FailOp", joined)
        self.assertNotIn("9999-super-secret", joined)

    @patch("backend.extensions._get_current_schema_name", return_value="acme")
    async def test_logs_unexpected_exception_as_error(self, _mock_schema):
        with self.assertLogs("backend.extensions", level="ERROR") as cm:
            result = await _dummy_schema.execute(
                "query CrashOp { crash }",
                context_value={},
            )

        self.assertIsNotNone(result.errors)
        joined = "\n".join(cm.output)
        self.assertIn("ERROR:backend.extensions", joined)
        self.assertIn("CrashOp", joined)
        self.assertIn("ValueError: unexpected db failure", joined)
