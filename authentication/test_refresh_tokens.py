from types import SimpleNamespace
import jwt
import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth.hashers import make_password
from django_tenants.utils import schema_context

from authentication.services import (
    ALGORITHM,
    JWT_SECRET,
    create_jwt_token,
    issue_refresh_token,
    revoke_all_refresh_tokens,
    revoke_refresh_token,
    rotate_refresh_token,
)
from backend.schema import schema
from employees.models import Employee, RefreshToken


@pytest.fixture
def tenant_employee(tenant_schema):
    with schema_context(tenant_schema.schema_name):
        emp = Employee.objects.create(
            name="Test User",
            email="refresh@example.com",
            password=make_password("Pass123!"),
            is_active=True,
            is_email_verified=True,
        )
        emp._jwt_schema_name = tenant_schema.schema_name
        return emp


def test_issue_and_rotate_refresh_token(tenant_schema, tenant_employee):
    schema_name = tenant_schema.schema_name

    with schema_context(schema_name):
        raw_jwt_1 = issue_refresh_token(tenant_employee, schema_name)
        payload_1 = jwt.decode(raw_jwt_1, JWT_SECRET, algorithms=[ALGORITHM])

        assert payload_1["role"] == "refresh"
        assert payload_1["schema_name"] == schema_name
        assert RefreshToken.objects.filter(jti=payload_1["jti"], is_revoked=False).exists()

    emp, ret_schema, access_token, raw_jwt_2 = rotate_refresh_token(raw_jwt_1)

    assert emp.id == tenant_employee.id
    assert ret_schema == schema_name
    assert access_token
    assert raw_jwt_2 != raw_jwt_1

    access_payload = jwt.decode(access_token, JWT_SECRET, algorithms=[ALGORITHM])
    assert access_payload["role"] == "employee"
    assert access_payload["user_id"] == tenant_employee.id

    payload_2 = jwt.decode(raw_jwt_2, JWT_SECRET, algorithms=[ALGORITHM])
    with schema_context(schema_name):
        rt1 = RefreshToken.objects.get(jti=payload_1["jti"])
        rt2 = RefreshToken.objects.get(jti=payload_2["jti"])
        assert rt1.is_revoked is True
        assert rt2.is_revoked is False
        assert rt1.family_id == rt2.family_id


def test_replay_revoked_refresh_token_revokes_entire_family(tenant_schema, tenant_employee):
    schema_name = tenant_schema.schema_name

    with schema_context(schema_name):
        rt_1 = issue_refresh_token(tenant_employee, schema_name)

    _, _, _, rt_2 = rotate_refresh_token(rt_1)

    # Replaying rt_1 (already rotated/revoked) must fail and revoke rt_2 as well.
    with pytest.raises(ValueError, match="already been used"):
        rotate_refresh_token(rt_1)

    payload_2 = jwt.decode(rt_2, JWT_SECRET, algorithms=[ALGORITHM])
    with schema_context(schema_name):
        assert RefreshToken.objects.get(jti=payload_2["jti"]).is_revoked is True


def test_revoke_single_and_all_refresh_tokens(tenant_schema, tenant_employee):
    schema_name = tenant_schema.schema_name

    with schema_context(schema_name):
        rt_a = issue_refresh_token(tenant_employee, schema_name)
        rt_b = issue_refresh_token(tenant_employee, schema_name)

    revoke_refresh_token(rt_a)
    with pytest.raises(ValueError, match="already been used"):
        rotate_refresh_token(rt_a)

    # rt_b is in a different family, still active until revoke_all_refresh_tokens
    count = revoke_all_refresh_tokens(tenant_employee, schema_name)
    assert count == 1

    with pytest.raises(ValueError, match="already been used"):
        rotate_refresh_token(rt_b)


def test_graphql_refresh_and_logout_mutations(tenant_schema, tenant_employee):
    schema_name = tenant_schema.schema_name

    with schema_context(schema_name):
        rt_1 = issue_refresh_token(tenant_employee, schema_name)

    # 1. refreshToken mutation
    refresh_query = """
    mutation($rt: String!) {
      refreshToken(refreshToken: $rt) {
        token
        refreshToken
      }
    }
    """
    res = async_to_sync(schema.execute)(
        refresh_query,
        variable_values={"rt": rt_1},
        context_value=SimpleNamespace(request=None, user=None),
    )
    assert res.errors is None
    rt_2 = res.data["refreshToken"]["refreshToken"]
    assert res.data["refreshToken"]["token"]
    assert rt_2 != rt_1

    # 2. logout mutation revokes rt_2
    logout_query = """
    mutation($rt: String!) {
      logout(refreshToken: $rt) {
        message
      }
    }
    """
    res_out = async_to_sync(schema.execute)(
        logout_query,
        variable_values={"rt": rt_2},
        context_value=SimpleNamespace(request=None, user=None),
    )
    assert res_out.errors is None
    assert "Logged out" in res_out.data["logout"]["message"]

    # 3. logoutAll mutation revokes remaining active tokens for authenticated user
    with schema_context(schema_name):
        issue_refresh_token(tenant_employee, schema_name)

    access_jwt = create_jwt_token(tenant_employee, schema_name)
    fake_request = SimpleNamespace(
        headers={"Authorization": f"Bearer {access_jwt}"},
        META={},
    )
    logout_all_query = """
    mutation {
      logoutAll {
        message
      }
    }
    """
    res_all = async_to_sync(schema.execute)(
        logout_all_query,
        context_value=SimpleNamespace(request=fake_request, user=None),
    )
    assert res_all.errors is None
    assert "1 device(s)" in res_all.data["logoutAll"]["message"]
