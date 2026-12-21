# authentication/services.py

import re
import jwt
import secrets
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils import timezone
from asgiref.sync import sync_to_async
from django_tenants.utils import schema_context

logger = logging.getLogger(__name__)

JWT_SECRET            = getattr(settings, "JWT_SECRET", settings.SECRET_KEY)
ALGORITHM             = getattr(settings, "JWT_ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRES  = getattr(settings, "JWT_ACCESS_EXPIRES_SECONDS", 3600)
MAX_PIN_ATTEMPTS      = getattr(settings, "AUTH_PIN_MAX_ATTEMPTS", 5)

TENANT_DOMAIN_SUFFIX  = getattr(settings, "TENANT_DOMAIN_SUFFIX", "localhost")


def create_jwt_token(
    employee,
    schema_name: str,
    expires_in: int = ACCESS_TOKEN_EXPIRES,
) -> str:
    now = timezone.now()

    payload = {
        "user_id":     employee.id,
        "schema_name": schema_name,
        "role":        "employee",
        "iat":         int(now.timestamp()),
        "exp":         int((now + timedelta(seconds=expires_in)).timestamp()),
    }

    token = jwt.encode(payload, JWT_SECRET, algorithm=ALGORITHM)

    if isinstance(token, bytes):
        token = token.decode("utf-8")

    return token


def _load_employee_from_schema(schema_name: str, user_id: int):
    from employees.models import Employee

    with schema_context(schema_name):
        return Employee.objects.get(id=user_id)


async def decode_jwt_token(
    token: str,
    expected_schema_name: str | None = None,
):
    from jwt import ExpiredSignatureError, InvalidTokenError, DecodeError
    from employees.models import Employee

    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[ALGORITHM])

        if payload.get("role") == "superadmin":
            return None

        user_id     = payload.get("user_id")
        schema_name = payload.get("schema_name")

        if not user_id or not schema_name:
            return None

        if expected_schema_name and schema_name != expected_schema_name:
            logger.warning(
                "Rejected JWT for schema %s on schema %s",
                schema_name,
                expected_schema_name,
            )
            return None

        employee = await sync_to_async(
            _load_employee_from_schema
        )(schema_name, user_id)

        if not employee.is_active:
            return None

        employee._jwt_schema_name = schema_name

        return employee

    except (ExpiredSignatureError, InvalidTokenError, DecodeError):
        return None

    except Employee.DoesNotExist:
        # Token is valid but the employee row is gone — treat as
        # unauthenticated rather than an error.
        return None

    # Anything else (DB outage, programming error) must propagate so it
    # surfaces as a 500 + Sentry event instead of a silent "unauthenticated"
    # that triggers pointless refresh-token flows.


def create_super_admin_jwt(
    admin,
    expires_in: int = ACCESS_TOKEN_EXPIRES,
) -> str:
    now = timezone.now()

    payload = {
        "super_admin_id": admin.id,
        "role":           "superadmin",
        "iat":            int(now.timestamp()),
        "exp":            int((now + timedelta(seconds=expires_in)).timestamp()),
    }

    token = jwt.encode(payload, JWT_SECRET, algorithm=ALGORITHM)

    if isinstance(token, bytes):
        token = token.decode("utf-8")

    return token


async def decode_super_admin_jwt(token: str):
    from jwt import ExpiredSignatureError, InvalidTokenError, DecodeError
    from tenants.models import SuperAdmin

    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[ALGORITHM])

        if payload.get("role") != "superadmin":
            return None

        admin_id = payload.get("super_admin_id")

        if not admin_id:
            return None

        admin = await sync_to_async(SuperAdmin.objects.get)(
            id=admin_id,
            is_active=True,
        )

        return admin

    except (ExpiredSignatureError, InvalidTokenError, DecodeError):
        return None

    except Exception:
        return None


def build_auth_payload(
    employee,
    schema_name: str,
    is_new_user: bool = False,
) -> dict:
    token = create_jwt_token(employee, schema_name)

    with schema_context(schema_name):
        employee = (
            type(employee).objects
            .prefetch_related("roles__permissions")
            .get(pk=employee.pk)
        )
        roles = [role.name for role in employee.roles.all()]
        permissions = list({
            perm.code
            for role in employee.roles.all()
            for perm in role.permissions.all()
        })
        refresh_token = issue_refresh_token(employee, schema_name)

    return {
        "token":         token,
        "refresh_token": refresh_token,
        "user_id":       employee.id,
        "name":          employee.name,
        "email":         employee.email,
        "roles":         roles,
        "permissions":   permissions,
        "schema_name":   schema_name,
        "is_new_user":   is_new_user,
    }


# ======================================================
# EmailIndex fast-path helpers
# ======================================================

def _index_get(email: str):
    from tenants.models import EmailIndex

    try:
        return EmailIndex.objects.get(email__iexact=email)
    except EmailIndex.DoesNotExist:
        return None


def _index_schemas(email: str) -> list:
    """
    All tenant schemas indexed for this email.
    Falls back to the legacy single `schema_name` field for rows
    written before `schema_names` existed. Empty list = unknown.
    """
    row = _index_get(email)
    if row is None:
        return []
    return list(row.schema_names) if row.schema_names else [row.schema_name]


def _index_lookup(email: str) -> str | None:
    """Primary (first) indexed schema for this email, or None."""
    schemas = _index_schemas(email)
    return schemas[0] if schemas else None


def _index_upsert(email: str, schema_name: str) -> None:
    """Add `schema_name` to the email's indexed schema set (idempotent)."""
    from django.db import transaction
    from tenants.models import EmailIndex

    email_key = email.lower()
    with transaction.atomic():
        row, _ = EmailIndex.objects.select_for_update().get_or_create(
            email=email_key,
            defaults={"schema_name": schema_name, "schema_names": [schema_name]},
        )
        schemas = list(row.schema_names) if row.schema_names else [row.schema_name]
        if schema_name in schemas:
            return
        schemas.append(schema_name)
        row.schema_names = schemas
        row.schema_name = schemas[0]
        row.save(update_fields=["schema_name", "schema_names", "updated_at"])


def _index_remove(email: str, schema_name: str) -> None:
    """Remove one schema from the email's index; delete row when empty."""
    from django.db import transaction
    from tenants.models import EmailIndex

    with transaction.atomic():
        row = _index_get(email)
        if row is None:
            return
        # Re-fetch under lock inside the transaction.
        row = EmailIndex.objects.select_for_update().get(pk=row.pk)
        schemas = list(row.schema_names) if row.schema_names else [row.schema_name]
        if schema_name in schemas:
            schemas.remove(schema_name)
        if not schemas:
            row.delete()
            return
        row.schema_names = schemas
        row.schema_name = schemas[0]
        row.save(update_fields=["schema_name", "schema_names", "updated_at"])


def _index_delete(email: str) -> None:
    from tenants.models import EmailIndex

    EmailIndex.objects.filter(email__iexact=email).delete()


def index_employee_email(email: str, schema_name: str) -> None:
    if email:
        _index_upsert(email, schema_name)


def deindex_employee_email(email: str, schema_name: str | None = None) -> None:
    """
    Remove an employee's email from the index. When `schema_name` is
    given only that schema is removed (the email may exist in other
    tenants); without it the whole row is deleted (legacy behaviour).
    """
    if not email:
        return
    if schema_name:
        _index_remove(email, schema_name)
    else:
        _index_delete(email)


def find_existing_google_user(google_id: str, email: str):
    from tenants.models import Business
    from employees.models import Employee, SocialAccount

    for indexed_schema in (_index_schemas(email) if email else []):
        with schema_context(indexed_schema):
            try:
                account = (
                    SocialAccount.objects
                    .select_related("employee")
                    .get(provider="google", provider_id=google_id)
                )
                return account.employee, indexed_schema
            except SocialAccount.DoesNotExist:
                pass

            try:
                employee = Employee.objects.get(
                    email__iexact=email,
                    is_active=True,
                )
                SocialAccount.objects.create(
                    employee=employee,
                    provider="google",
                    provider_id=google_id,
                    email=email,
                    name=employee.name,
                    picture_url=None,
                )
                logger.info(
                    "Auto-linked Google account for %s in schema %s (index hit)",
                    email,
                    indexed_schema,
                )
                return employee, indexed_schema
            except Employee.DoesNotExist:
                _index_remove(email, indexed_schema)

    for tenant in Business.objects.exclude(schema_name="public"):

        with schema_context(tenant.schema_name):

            try:
                account = (
                    SocialAccount.objects
                    .select_related("employee")
                    .get(provider="google", provider_id=google_id)
                )
                if email:
                    _index_upsert(email, tenant.schema_name)
                return account.employee, tenant.schema_name

            except SocialAccount.DoesNotExist:
                pass

            if email:
                try:
                    employee = Employee.objects.get(
                        email__iexact=email,
                        is_active=True,
                    )

                    SocialAccount.objects.create(
                        employee=employee,
                        provider="google",
                        provider_id=google_id,
                        email=email,
                        name=employee.name,
                        picture_url=None,
                    )

                    logger.info(
                        "Auto-linked Google account for %s in schema %s",
                        email,
                        tenant.schema_name,
                    )

                    _index_upsert(email, tenant.schema_name)

                    return employee, tenant.schema_name

                except Employee.DoesNotExist:
                    pass

    return None, None


def _slugify(text: str) -> str:
    slug = text.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_-]+", "_", slug)
    slug = re.sub(r"^-+|-+$", "", slug)

    if slug and slug[0].isdigit():
        slug = "b_" + slug

    return slug[:50]


def _unique_schema_name(base: str) -> str:
    from tenants.models import Business

    name, counter = base, 1

    while Business.objects.filter(schema_name=name).exists():
        name = f"{base}_{counter}"
        counter += 1

    return name


def create_new_tenant_and_admin(
    user_info: dict,
    business_name: str,
    set_unusable_password: bool = True,
) -> tuple:
    from tenants.models import Business, Domain
    from employees.models import Employee, Role, RolePermission, Permission, SocialAccount
    from django.db import transaction
    from django.core.management import call_command
    from employees.permissions_loader import load_permissions

    base_slug   = _slugify(business_name)
    schema_name = _unique_schema_name(base_slug)

    business = Business(
        schema_name=schema_name,
        name=business_name,
    )
    business.save()

    try:
        call_command(
            "migrate_schemas",
            schema_name=schema_name,
            interactive=False,
            verbosity=0,
        )
    except Exception:
        logger.error(
            "Failed to migrate schema '%s' for new tenant '%s' "
            "-- rolling back tenant.",
            schema_name,
            business_name,
            exc_info=True,
        )
        business.delete()
        raise

    Domain.objects.create(
        tenant=business,
        domain=f"{schema_name}.{TENANT_DOMAIN_SUFFIX}",
        is_primary=True,
    )

    try:
        with schema_context(schema_name):

            load_permissions()

            with transaction.atomic():

                admin_role, _ = Role.objects.get_or_create(name="Admin")

                all_permissions = list(Permission.objects.all())
                RolePermission.objects.bulk_create(
                    [
                        RolePermission(role=admin_role, permission=perm)
                        for perm in all_permissions
                    ],
                    ignore_conflicts=True,
                )

                email = (
                    user_info["email"]
                    or f"google_{user_info.get('provider_id')}@noemail.local"
                )

                employee = Employee(
                    name=user_info.get("name") or "Admin",
                    email=email,
                    is_active=True,
                    is_email_verified=True,
                    is_superuser=True,
                )

                if set_unusable_password:
                    employee.set_unusable_password()

                employee.save()
                employee.roles.add(admin_role)

                if user_info.get("provider_id"):
                    SocialAccount.objects.create(
                        employee=employee,
                        provider="google",
                        provider_id=user_info["provider_id"],
                        email=email,
                        name=user_info.get("name") or "",
                        picture_url=user_info.get("picture_url"),
                    )

    except Exception:
        logger.error(
            "Failed to create admin employee for new tenant '%s' (schema: %s) "
            "-- rolling back tenant.",
            business_name,
            schema_name,
            exc_info=True,
        )
        business.delete()
        raise

    _index_upsert(email, schema_name)

    logger.info(
        "Created new tenant '%s' (schema: %s)",
        business_name,
        schema_name,
    )

    return employee, schema_name


def find_employee_by_email(email: str):
    from tenants.models import Business
    from employees.models import Employee

    for indexed_schema in _index_schemas(email):
        with schema_context(indexed_schema):
            try:
                employee = (
                    Employee.objects
                    .prefetch_related("roles__permissions")
                    .get(email__iexact=email, is_active=True)
                )
                return employee, indexed_schema
            except Employee.DoesNotExist:
                _index_remove(email, indexed_schema)

    for tenant in Business.objects.exclude(schema_name="public"):

        with schema_context(tenant.schema_name):

            try:
                employee = (
                    Employee.objects
                    .prefetch_related("roles__permissions")
                    .get(email__iexact=email, is_active=True)
                )
                _index_upsert(email, tenant.schema_name)
                return employee, tenant.schema_name

            except Employee.DoesNotExist:
                continue

    return None, None


def find_employee_by_email_in_schema(email: str, schema_name: str):
    from employees.models import Employee

    if not schema_name or schema_name == "public":
        return None

    with schema_context(schema_name):
        try:
            return (
                Employee.objects
                .prefetch_related("roles__permissions")
                .get(email__iexact=email, is_active=True)
            )
        except Employee.DoesNotExist:
            return None


def find_all_employees_by_email(email: str) -> list[dict]:
    """
    Scan every tenant schema and return EVERY active employee matching
    this email — not just the first match. Used only by login(), which
    needs to know if this email is ambiguous (exists as a valid account
    in more than one business) before deciding whether to log in
    directly or ask the user to choose a business.

    Uses the EmailIndex fast path when a row exists: `schema_names`
    holds every tenant schema where this email has an employee, so the
    ambiguity check costs one query per *matching* schema instead of
    one per tenant. When no index row exists (legacy data), falls back
    to a full scan and heals the index from the results.

    Caveat: the index is maintained on every employee create/update/
    delete, so a row is assumed complete. If it ever drifts, an
    ambiguous email could be under-reported — the full-scan fallback
    on missing rows keeps pre-index data correct.

    Returns a list of dicts: [{"employee": ..., "schema_name": ...,
    "business_name": ...}, ...]
    """
    from tenants.models import Business
    from employees.models import Employee

    tenants = {
        t.schema_name: t
        for t in Business.objects.exclude(schema_name="public")
    }

    indexed = _index_schemas(email)
    if indexed:
        candidate_schemas = [s for s in indexed if s in tenants]
    else:
        candidate_schemas = list(tenants.keys())

    matches = []

    for schema_name in candidate_schemas:
        tenant = tenants[schema_name]
        with schema_context(schema_name):
            try:
                employee = (
                    Employee.objects
                    .prefetch_related("roles__permissions")
                    .get(email__iexact=email, is_active=True)
                )
                matches.append({
                    "employee":      employee,
                    "schema_name":   schema_name,
                    "business_name": tenant.name,
                })
                if not indexed:
                    _index_upsert(email, schema_name)
            except Employee.DoesNotExist:
                if indexed:
                    _index_remove(email, schema_name)
                continue

    return matches


def _hash_pin(pin: str) -> str:
    return make_password(pin)


def _check_pin(stored_pin: str, raw_pin: str) -> bool:
    # All PINs are stored hashed via make_password — never compare
    # plaintext. (Legacy plaintext rows, if any, must be re-issued.)
    return check_password(raw_pin, stored_pin)


def _validate_new_password(password: str) -> None:
    """Enforce AUTH_PASSWORD_VALIDATORS; surface as ValueError so
    GraphQL mutations convert it to a clean GraphQLError."""
    try:
        validate_password(password)
    except ValidationError as exc:
        raise ValueError("; ".join(exc.messages))


def _increment_pin_attempts(record):
    record.attempts += 1
    update_fields = ["attempts"]
    if record.attempts >= MAX_PIN_ATTEMPTS:
        record.delete()
        return
    record.save(update_fields=update_fields)


def create_pending_registration(email: str, business_name: str) -> str:
    from tenants.models import PendingRegistration
    from authentication.models import generate_pin

    pin = generate_pin()

    # Preserve the attempts counter across re-requests: otherwise an
    # attacker could reset their guess budget by requesting a new PIN
    # after every few wrong attempts. The record is only deleted after
    # MAX_PIN_ATTEMPTS wrong guesses or successful verification.
    existing = PendingRegistration.objects.filter(email__iexact=email).first()
    if existing:
        existing.business_name = business_name
        existing.pin = _hash_pin(pin)
        existing.expires_at = timezone.now() + timedelta(minutes=30)
        existing.save(update_fields=["business_name", "pin", "expires_at"])
    else:
        PendingRegistration.objects.create(
            email=email,
            business_name=business_name,
            pin=_hash_pin(pin),
        )

    logger.info("Created pending registration for %s", email)

    return pin


def verify_pending_registration(email: str, pin: str):
    from tenants.models import PendingRegistration

    try:
        pending = PendingRegistration.objects.get(email__iexact=email)
    except PendingRegistration.DoesNotExist:
        raise ValueError(
            "No pending registration found for this email. "
            "Please request a new PIN."
        )

    if pending.is_expired:
        pending.delete()
        raise ValueError("PIN has expired. Please request a new one.")

    if pending.attempts >= MAX_PIN_ATTEMPTS:
        pending.delete()
        raise ValueError("Too many incorrect attempts. Please request a new PIN.")

    if not _check_pin(pending.pin, pin):
        _increment_pin_attempts(pending)
        raise ValueError("Incorrect PIN. Please try again.")

    return pending


def complete_pending_registration(
    pending,
    name: str,
    password: str,
) -> tuple:
    user_info = {
        "email":       pending.email,
        "name":        "",
        "provider_id": None,
        "picture_url": None,
    }

    employee, schema_name = create_new_tenant_and_admin(
        user_info=user_info,
        business_name=pending.business_name,
        set_unusable_password=False,
    )

    _validate_new_password(password)

    with schema_context(schema_name):

        employee.name = name
        employee.set_password(password)
        employee.save(update_fields=["name", "password"])

        employee = (
            type(employee).objects
            .prefetch_related("roles__permissions")
            .get(pk=employee.pk)
        )

    pending.delete()

    logger.info("Completed pending registration for %s", pending.email)

    return employee, schema_name


def create_password_reset_request(
    email: str,
    schema_name: str | None = None,
) -> tuple:
    from tenants.models import Business, PasswordResetRequest
    from authentication.models import generate_pin

    schema_clean = (schema_name or "").strip()

    if schema_clean:
        employee = find_employee_by_email_in_schema(email, schema_clean)
        if not employee:
            raise ValueError("No active account found for this email.")
        target_schema = schema_clean
        business_name = (
            Business.objects.filter(schema_name=schema_clean)
            .values_list("name", flat=True)
            .first()
        )
    else:
        matches = find_all_employees_by_email(email)
        if not matches:
            raise ValueError("No active account found for this email.")
        if len(matches) == 1:
            employee = matches[0]["employee"]
            target_schema = matches[0]["schema_name"]
            business_name = matches[0]["business_name"]
        else:
            # Ambiguous email across multiple businesses: defer schema
            # selection until after PIN verification so we don't leak
            # business membership to unauthenticated callers.
            employee = matches[0]["employee"]
            target_schema = ""
            business_name = None

    pin = generate_pin()

    # Preserve attempts across re-requests and scope by (email, schema_name)
    # so concurrent reset requests for different businesses don't collide.
    existing = PasswordResetRequest.objects.filter(
        email__iexact=email,
        schema_name=target_schema,
    ).first()
    if existing:
        existing.pin = _hash_pin(pin)
        existing.expires_at = timezone.now() + timedelta(minutes=15)
        existing.save(update_fields=["pin", "expires_at"])
    else:
        PasswordResetRequest.objects.create(
            email=email,
            pin=_hash_pin(pin),
            schema_name=target_schema,
        )

    logger.info("Created password reset request for %s", email)

    return employee, target_schema, business_name, pin


def verify_password_reset_pin(
    email: str,
    pin: str,
    schema_name: str = "",
):
    from tenants.models import PasswordResetRequest

    request = None
    if schema_name:
        request = PasswordResetRequest.objects.filter(
            email__iexact=email,
            schema_name=schema_name,
        ).first()
    if request is None:
        request = PasswordResetRequest.objects.filter(
            email__iexact=email,
            schema_name="",
        ).first()
    if request is None and not schema_name:
        # Fallback for single-business requests when schema_name was
        # recorded at request time and omitted on verify/reset.
        qs = PasswordResetRequest.objects.filter(email__iexact=email)
        if qs.count() == 1:
            request = qs.first()

    if request is None:
        raise ValueError(
            "No password reset was requested for this email. "
            "Please start again."
        )

    if request.is_expired:
        request.delete()
        raise ValueError("PIN has expired. Please request a new one.")

    if request.attempts >= MAX_PIN_ATTEMPTS:
        request.delete()
        raise ValueError("Too many incorrect attempts. Please request a new PIN.")

    if not _check_pin(request.pin, pin):
        _increment_pin_attempts(request)
        raise ValueError("Incorrect PIN. Please try again.")

    return request


def complete_password_reset(
    email: str,
    pin: str,
    new_password: str,
    schema_name: str | None = None,
) -> dict:
    schema_clean = (schema_name or "").strip()
    reset_request = verify_password_reset_pin(email, pin, schema_clean)

    _validate_new_password(new_password)

    recorded_schema = getattr(reset_request, "schema_name", "") or ""
    if recorded_schema:
        if schema_clean and schema_clean != recorded_schema:
            raise ValueError("Reset PIN does not match the selected business.")
        target_schema = recorded_schema
    elif schema_clean:
        target_schema = schema_clean
    else:
        matches = find_all_employees_by_email(email)
        if len(matches) > 1:
            # Keep reset_request alive so the user can resubmit with the
            # chosen schema_name without requesting a new PIN.
            return {
                "choices": [
                    {
                        "schema_name": m["schema_name"],
                        "business_name": m["business_name"],
                    }
                    for m in matches
                ]
            }
        if len(matches) == 1:
            target_schema = matches[0]["schema_name"]
        else:
            reset_request.delete()
            raise ValueError("Account no longer exists.")

    employee = find_employee_by_email_in_schema(email, target_schema)

    if not employee:
        reset_request.delete()
        raise ValueError("Account no longer exists.")

    with schema_context(target_schema):
        employee.set_password(new_password)
        employee.save(update_fields=["password"])

        employee = (
            type(employee).objects
            .prefetch_related("roles__permissions")
            .get(pk=employee.pk)
        )

    reset_request.delete()

    logger.info("Password reset completed for %s in %s", email, target_schema)

    return {"employee": employee, "schema_name": target_schema}

# ======================================================
# REFRESH TOKEN — SERVICE LAYER
# ======================================================

REFRESH_TOKEN_EXPIRES = getattr(
    settings, "JWT_REFRESH_EXPIRES_SECONDS", 30 * 24 * 3600
)


def _create_refresh_token_db(employee, family_id: str):
    """
    Create and persist a new RefreshToken row for `employee`.
    Returns the RefreshToken instance.
    Must be called inside the correct tenant schema context.
    """
    from employees.models import RefreshToken

    jti = secrets.token_hex(32)  # 64-char hex jti

    return RefreshToken.objects.create(
        employee   = employee,
        jti        = jti,
        token_hash = "",
        family_id  = family_id,
        expires_at = timezone.now() + timedelta(seconds=REFRESH_TOKEN_EXPIRES),
    )


def _create_refresh_jwt(jti: str, schema_name: str) -> str:
    """
    Encode a minimal JWT whose only claim beyond standard ones is `jti`.
    The actual secret is stored server-side; this JWT is just a signed
    carrier so the client doesn't have to manage jti separately.
    """
    now = timezone.now()
    payload = {
        "jti":         jti,
        "schema_name": schema_name,
        "role":        "refresh",
        "iat":         int(now.timestamp()),
        "exp":         int((now + timedelta(seconds=REFRESH_TOKEN_EXPIRES)).timestamp()),
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm=ALGORITHM)
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return token


def issue_refresh_token(employee, schema_name: str) -> str:
    """
    Issue a brand-new refresh token for `employee` (called at login).
    A fresh `family_id` starts a new token family.
    Must be called inside the correct tenant schema context.
    Returns the refresh JWT string to give to the client.
    """
    family_id = secrets.token_hex(16)
    rt        = _create_refresh_token_db(employee, family_id)
    return _create_refresh_jwt(rt.jti, schema_name)


def rotate_refresh_token(refresh_jwt: str) -> tuple:
    """
    Validate a refresh JWT, revoke the old token, and issue a new one.

    Returns (employee, schema_name, new_access_token, new_refresh_jwt).

    Raises ValueError with a descriptive message on any failure:
      - expired / invalid JWT
      - token not found in DB
      - token revoked (replay detected → entire family revoked)
      - token expired (DB-level TTL exceeded)
      - employee inactive
    """
    from django.db import transaction
    from jwt import ExpiredSignatureError, InvalidTokenError, DecodeError
    from employees.models import Employee, RefreshToken

    # --- 1. Decode the JWT shell ---
    try:
        payload = jwt.decode(refresh_jwt, JWT_SECRET, algorithms=[ALGORITHM])
    except ExpiredSignatureError:
        raise ValueError("Refresh token has expired. Please log in again.")
    except (InvalidTokenError, DecodeError):
        raise ValueError("Invalid refresh token.")

    if payload.get("role") != "refresh":
        raise ValueError("Invalid refresh token.")

    jti         = payload.get("jti")
    schema_name = payload.get("schema_name")

    if not jti or not schema_name:
        raise ValueError("Malformed refresh token.")

    # --- 2. Look up & lock the DB record atomically ---
    error_message = None
    with schema_context(schema_name):
        with transaction.atomic():
            try:
                rt = (
                    RefreshToken.objects
                    .select_for_update()
                    .select_related("employee")
                    .get(jti=jti)
                )
            except RefreshToken.DoesNotExist:
                raise ValueError("Refresh token not found. Please log in again.")

            # --- 3. Replay detection: revoked token used → revoke entire family ---
            if rt.is_revoked:
                logger.warning(
                    "Revoked refresh token replayed for employee %s schema %s — "
                    "revoking entire family %s",
                    rt.employee_id, schema_name, rt.family_id,
                )
                RefreshToken.objects.filter(
                    employee=rt.employee, family_id=rt.family_id
                ).update(is_revoked=True)
                error_message = (
                    "This refresh token has already been used. "
                    "If this was not you, please log in again immediately."
                )

            # --- 4. DB-level expiry check ---
            elif rt.is_expired:
                rt.is_revoked = True
                rt.save(update_fields=["is_revoked"])
                error_message = "Refresh token has expired. Please log in again."

            elif not rt.employee.is_active:
                error_message = "Account is inactive."

            else:
                employee = rt.employee

                # --- 5. Revoke old token (rotation) ---
                rt.is_revoked = True
                rt.save(update_fields=["is_revoked"])

                # --- 6. Issue new token in same family ---
                new_rt = _create_refresh_token_db(employee, rt.family_id)
                new_refresh_jwt = _create_refresh_jwt(new_rt.jti, schema_name)

                # --- 7. Issue new access token ---
                new_access_token = create_jwt_token(employee, schema_name)

                employee._jwt_schema_name = schema_name

    if error_message:
        raise ValueError(error_message)

    return employee, schema_name, new_access_token, new_refresh_jwt


def revoke_refresh_token(refresh_jwt: str) -> None:
    """
    Revoke a single refresh token (used by logout).
    Silently succeeds if the token is already revoked or not found.
    """
    from jwt import ExpiredSignatureError, InvalidTokenError, DecodeError
    from employees.models import RefreshToken

    try:
        payload = jwt.decode(
            refresh_jwt, JWT_SECRET, algorithms=[ALGORITHM],
            options={"verify_exp": False},   # allow logout of expired tokens
        )
    except (InvalidTokenError, DecodeError):
        return   # nothing to revoke

    if payload.get("role") != "refresh":
        return

    jti         = payload.get("jti")
    schema_name = payload.get("schema_name")

    if not jti or not schema_name:
        return

    with schema_context(schema_name):
        RefreshToken.objects.filter(jti=jti).update(is_revoked=True)
        logger.debug("Revoked refresh token jti=%s", jti)


def revoke_all_refresh_tokens(employee, schema_name: str) -> int:
    """
    Revoke ALL active refresh tokens for `employee` in `schema_name`.
    Useful for 'log out from all devices'. Returns count revoked.
    Must be called inside the correct tenant schema context.
    """
    from employees.models import RefreshToken

    with schema_context(schema_name):
        count = RefreshToken.objects.filter(
            employee=employee, is_revoked=False
        ).update(is_revoked=True)
    logger.info(
        "Revoked %d refresh token(s) for employee %s schema %s",
        count, employee.id, schema_name,
    )
    return count
