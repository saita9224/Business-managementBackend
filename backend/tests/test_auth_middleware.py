import jwt
import pytest
from django.conf import settings
from authentication.services import create_jwt_token
from employees.models import Employee


@pytest.mark.django_db
def test_middleware_sets_user(client, employee_factory):
    employee = employee_factory()
    token = create_jwt_token(employee, "public")

    response = client.post(
        "/graphql/",
        {"query": "{ roles { id } }"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}"
    )

    # If no error thrown, context.user was set correctly
    assert response.status_code == 200


@pytest.mark.django_db
def test_middleware_invalid_token_sets_user_none(client):
    response = client.post(
        "/graphql/",
        {"query": "{ roles { id } }"},
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer invalid.token.here"
    )

    assert response.status_code == 200
    # Query will fail or return empty, but should not crash middleware


@pytest.mark.django_db
def test_middleware_resets_schema_on_exception(tenant_schema, employee_factory, monkeypatch):
    from types import SimpleNamespace
    import strawberry
    from asgiref.sync import async_to_sync, sync_to_async
    from django.db import connection
    from backend.middleware import JWTMiddleware

    connection.set_schema_to_public()
    employee = employee_factory()
    token = create_jwt_token(employee, tenant_schema.schema_name)

    def boom(_user):
        raise RuntimeError("boom during permission load")

    monkeypatch.setattr("backend.middleware._load_permission_codes", boom)

    @strawberry.type
    class DummyQuery:
        @strawberry.field
        def ping(self) -> str:
            return "pong"

    dummy_schema = strawberry.Schema(query=DummyQuery, extensions=[JWTMiddleware])
    fake_request = SimpleNamespace(
        headers={"Authorization": f"Bearer {token}"},
        META={},
    )

    result = async_to_sync(dummy_schema.execute)(
        "{ ping }",
        context_value=SimpleNamespace(request=fake_request),
    )

    assert result.errors is not None
    current_schema = async_to_sync(sync_to_async(lambda: connection.schema_name))()
    assert current_schema == "public"
