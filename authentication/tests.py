import jwt
from asgiref.sync import async_to_sync
from django.conf import settings
from django.test import SimpleTestCase

from authentication.models import generate_pin
from authentication.services import (
    ALGORITHM,
    JWT_SECRET,
    _slugify,
    create_jwt_token,
    create_super_admin_jwt,
    decode_jwt_token,
)


class AuthenticationUtilityTests(SimpleTestCase):
    def test_generate_pin_returns_six_digits(self):
        pin = generate_pin()

        self.assertEqual(len(pin), 6)
        self.assertTrue(pin.isdigit())

    def test_slugify_normalizes_business_names_for_schema_names(self):
        self.assertEqual(_slugify(" My Hotel & Bar "), "my_hotel_bar")
        self.assertEqual(_slugify("123 Cafe"), "b_123_cafe")

    def test_employee_jwt_contains_schema_and_employee_role(self):
        employee = type("EmployeeStub", (), {"id": 42})()

        token = create_jwt_token(employee, "demo_schema", expires_in=60)
        payload = jwt.decode(token, JWT_SECRET, algorithms=[ALGORITHM])

        self.assertEqual(payload["user_id"], 42)
        self.assertEqual(payload["schema_name"], "demo_schema")
        self.assertEqual(payload["role"], "employee")

    def test_employee_jwt_rejects_wrong_request_schema(self):
        employee = type("EmployeeStub", (), {"id": 42})()

        token = create_jwt_token(employee, "tenant_a", expires_in=60)
        user = async_to_sync(decode_jwt_token)(
            token,
            expected_schema_name="tenant_b",
        )

        self.assertIsNone(user)

    def test_super_admin_jwt_uses_superadmin_claims(self):
        admin = type("AdminStub", (), {"id": 7})()

        token = create_super_admin_jwt(admin, expires_in=60)
        payload = jwt.decode(
            token,
            getattr(settings, "JWT_SECRET", settings.SECRET_KEY),
            algorithms=[ALGORITHM],
        )

        self.assertEqual(payload["super_admin_id"], 7)
        self.assertEqual(payload["role"], "superadmin")


class MultiBusinessAuthTests(SimpleTestCase):
    def test_request_registration_allows_existing_email(self):
        from unittest.mock import MagicMock, patch
        from authentication.mutations import AuthMutation

        info = MagicMock()
        with (
            patch("authentication.mutations.rate_limit_registration"),
            patch("authentication.mutations.create_pending_registration", return_value="123456") as mock_create,
            patch("authentication.mutations.send_registration_pin") as mock_send,
        ):
            result = async_to_sync(AuthMutation().request_registration)(
                info=info,
                email="Owner@Example.com ",
                business_name=" Second Biz ",
            )

        self.assertEqual(result.email, "Owner@Example.com ")
        mock_create.assert_called_once_with("owner@example.com", "Second Biz")
        mock_send.assert_called_once_with(
            email="Owner@Example.com ",
            business_name=" Second Biz ",
            pin="123456",
        )

    def test_create_password_reset_request_defers_schema_when_ambiguous(self):
        from unittest.mock import MagicMock, patch
        from authentication.services import create_password_reset_request

        emp_a = MagicMock(name="Owner")
        emp_b = MagicMock(name="Owner")
        matches = [
            {"employee": emp_a, "schema_name": "biz_a", "business_name": "Biz A"},
            {"employee": emp_b, "schema_name": "biz_b", "business_name": "Biz B"},
        ]

        mock_qs = MagicMock()
        mock_qs.first.return_value = None

        with (
            patch("authentication.services.find_all_employees_by_email", return_value=matches),
            patch("tenants.models.PasswordResetRequest.objects.filter", return_value=mock_qs),
            patch("tenants.models.PasswordResetRequest.objects.create") as mock_create,
        ):
            _emp, target_schema, business_name, pin = create_password_reset_request("owner@example.com")

        self.assertEqual(target_schema, "")
        self.assertIsNone(business_name)
        self.assertEqual(len(pin), 6)
        self.assertEqual(mock_create.call_args.kwargs["schema_name"], "")

    def test_complete_password_reset_returns_choices_then_resets_selected_schema(self):
        from contextlib import nullcontext
        from unittest.mock import MagicMock, patch
        from authentication.services import complete_password_reset

        reset_req = MagicMock(schema_name="")
        matches = [
            {"employee": MagicMock(), "schema_name": "biz_a", "business_name": "Biz A"},
            {"employee": MagicMock(), "schema_name": "biz_b", "business_name": "Biz B"},
        ]

        # Step 1: no schema_name -> returns choices without deleting reset_req
        with (
            patch("authentication.services.verify_password_reset_pin", return_value=reset_req),
            patch("authentication.services._validate_new_password"),
            patch("authentication.services.find_all_employees_by_email", return_value=matches),
        ):
            step1 = complete_password_reset("owner@example.com", "123456", "NewStrongPass123!")

        self.assertEqual(
            step1,
            {
                "choices": [
                    {"schema_name": "biz_a", "business_name": "Biz A"},
                    {"schema_name": "biz_b", "business_name": "Biz B"},
                ]
            },
        )
        reset_req.delete.assert_not_called()

        # Step 2: schema_name="biz_a" -> updates only biz_a and deletes reset_req
        emp_a = MagicMock(pk=10)
        with (
            patch("authentication.services.verify_password_reset_pin", return_value=reset_req),
            patch("authentication.services._validate_new_password"),
            patch("authentication.services.find_employee_by_email_in_schema", return_value=emp_a) as mock_find,
            patch("authentication.services.schema_context", return_value=nullcontext()),
        ):
            # Avoid hitting DB on type(emp_a).objects.prefetch_related(...).get(...)
            emp_cls = type(emp_a)
            emp_cls.objects = MagicMock()
            emp_cls.objects.prefetch_related.return_value.get.return_value = emp_a

            step2 = complete_password_reset(
                "owner@example.com",
                "123456",
                "NewStrongPass123!",
                schema_name="biz_a",
            )

        mock_find.assert_called_once_with("owner@example.com", "biz_a")
        emp_a.set_password.assert_called_once_with("NewStrongPass123!")
        emp_a.save.assert_called_once_with(update_fields=["password"])
        reset_req.delete.assert_called_once()
        self.assertEqual(step2["schema_name"], "biz_a")
