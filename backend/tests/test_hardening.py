"""Tests for Phase 1/2 hardening: rate limiting, JWT decode narrowing,
permission-code caching."""

from types import SimpleNamespace
from unittest.mock import patch

import jwt
import pytest
from asgiref.sync import async_to_sync
from django.core.cache import cache
from graphql import GraphQLError

from backend.throttling import check_rate_limit, get_client_ip


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------

class TestCheckRateLimit:
    def test_allows_up_to_limit_then_blocks(self):
        for _ in range(3):
            check_rate_limit("test:allow", limit=3, window_seconds=60)

        with pytest.raises(GraphQLError, match="Too many attempts"):
            check_rate_limit("test:allow", limit=3, window_seconds=60)

    def test_counter_is_shared_across_calls(self):
        """Each call increments the same counter (atomic add+incr path)."""
        check_rate_limit("test:shared", limit=10, window_seconds=60)
        check_rate_limit("test:shared", limit=10, window_seconds=60)

        with pytest.raises(GraphQLError):
            # limit=2 means the third call must fail
            check_rate_limit("test:shared", limit=2, window_seconds=60)

    def test_different_keys_are_independent(self):
        check_rate_limit("test:a", limit=1, window_seconds=60)
        with pytest.raises(GraphQLError):
            check_rate_limit("test:a", limit=1, window_seconds=60)
        # different key still allowed
        check_rate_limit("test:b", limit=1, window_seconds=60)

    def test_fails_open_on_cache_error(self):
        with patch("backend.throttling.cache.incr", side_effect=RuntimeError("redis down")):
            # must not raise — auth is never blocked by cache infra issues
            check_rate_limit("test:failopen", limit=1, window_seconds=60)


class TestGetClientIp:
    def _info(self, meta):
        request = SimpleNamespace(META=meta)
        return SimpleNamespace(context=SimpleNamespace(request=request))

    def test_uses_remote_addr_by_default(self, settings):
        settings.TRUST_X_FORWARDED_FOR = False
        info = self._info({
            "REMOTE_ADDR": "1.2.3.4",
            "HTTP_X_FORWARDED_FOR": "9.9.9.9",
        })
        assert get_client_ip(info) == "1.2.3.4"

    def test_trusts_xff_only_when_enabled(self, settings):
        settings.TRUST_X_FORWARDED_FOR = True
        info = self._info({
            "REMOTE_ADDR": "1.2.3.4",
            "HTTP_X_FORWARDED_FOR": "9.9.9.9, 8.8.8.8",
        })
        assert get_client_ip(info) == "9.9.9.9"

    def test_xff_ignored_when_disabled(self, settings):
        settings.TRUST_X_FORWARDED_FOR = False
        info = self._info({
            "REMOTE_ADDR": "1.2.3.4",
            "HTTP_X_FORWARDED_FOR": "9.9.9.9",
        })
        assert get_client_ip(info) == "1.2.3.4"

    def test_unknown_when_no_request(self):
        assert get_client_ip(SimpleNamespace(context={})) == "unknown"


# ---------------------------------------------------------------------------
# JWT decode exception narrowing
# ---------------------------------------------------------------------------

class TestDecodeJwtToken:
    def test_invalid_token_returns_none(self):
        from authentication.services import decode_jwt_token
        assert async_to_sync(decode_jwt_token)("not.a.token") is None

    def test_expired_token_returns_none(self):
        from authentication.services import decode_jwt_token, JWT_SECRET, ALGORITHM
        from datetime import timedelta
        from django.utils import timezone

        payload = {
            "user_id": 1,
            "schema_name": "public",
            "role": "employee",
            "iat": int(timezone.now().timestamp()),
            "exp": int((timezone.now() - timedelta(seconds=1)).timestamp()),
        }
        token = jwt.encode(payload, JWT_SECRET, algorithm=ALGORITHM)
        assert async_to_sync(decode_jwt_token)(token) is None

    def test_missing_employee_returns_none(self, tenant_schema, employee_factory):
        """Valid token but employee row gone -> unauthenticated, not error."""
        from authentication.services import decode_jwt_token, create_jwt_token

        from django_tenants.utils import schema_context

        employee = employee_factory()
        token = create_jwt_token(employee, tenant_schema.schema_name)
        with schema_context(tenant_schema.schema_name):
            employee.delete()

        assert async_to_sync(decode_jwt_token)(token) is None

    def test_unexpected_error_propagates(self):
        """DB outages / programming errors must NOT masquerade as auth failures."""
        from authentication.services import decode_jwt_token, create_jwt_token

        class FakeEmployee:
            id = 1

        token = create_jwt_token(FakeEmployee(), "public")

        with patch(
            "authentication.services._load_employee_from_schema",
            side_effect=RuntimeError("db connection lost"),
        ):
            with pytest.raises(RuntimeError, match="db connection lost"):
                async_to_sync(decode_jwt_token)(token)

    def test_superadmin_token_returns_none(self):
        from authentication.services import decode_jwt_token, JWT_SECRET, ALGORITHM
        from django.utils import timezone
        from datetime import timedelta

        payload = {
            "role": "superadmin",
            "iat": int(timezone.now().timestamp()),
            "exp": int((timezone.now() + timedelta(hours=1)).timestamp()),
        }
        token = jwt.encode(payload, JWT_SECRET, algorithm=ALGORITHM)
        assert async_to_sync(decode_jwt_token)(token) is None


# ---------------------------------------------------------------------------
# Permission code caching
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestPermissionCodeCache:
    def test_second_call_hits_cache(self, tenant_schema, employee_with_role_permission):
        """After first load, removing the DB row must not change the result
        within the TTL — proving the cache is actually used."""
        from django_tenants.utils import schema_context
        from backend.middleware import _load_permission_codes
        from employees.models import RolePermission

        user = employee_with_role_permission

        with schema_context(tenant_schema.schema_name):
            first = _load_permission_codes(user)
            assert "employee.view" in first

            # Delete the underlying grant — cached result must be unchanged
            RolePermission.objects.all().delete()

            second = _load_permission_codes(user)
            assert second == first

    def test_cache_cleared_returns_fresh_codes(self, tenant_schema, employee_with_role_permission):
        from django_tenants.utils import schema_context
        from django.core.cache import cache
        from backend.middleware import _load_permission_codes
        from employees.models import RolePermission

        user = employee_with_role_permission

        with schema_context(tenant_schema.schema_name):
            first = _load_permission_codes(user)
            cache.clear()

            RolePermission.objects.all().delete()
            second = _load_permission_codes(user)
            assert "employee.view" not in second
            assert second != first

    def test_admin_gets_wildcard(self, tenant_schema):
        from django_tenants.utils import schema_context
        from backend.middleware import _load_permission_codes
        from employees.models import Employee, Role, EmployeeRole

        with schema_context(tenant_schema.schema_name):
            user = Employee.objects.create(name="Boss", email="boss@example.com")
            role = Role.objects.create(name="Admin")
            EmployeeRole.objects.create(employee=user, role=role)

            assert _load_permission_codes(user) == {"*"}
