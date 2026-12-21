# backend/backdating.py

"""
Backdating guardrails for business timestamps.

Business records carry two times:
  - the business timestamp (occurred_at / paid_at / expense_date) — when the
    transaction actually happened, user-supplied and backdatable
  - created_at — when the record was entered, never user-controlled

Rules enforced here:
  - business timestamps may not be in the future
  - business timestamps may not be older than MAX_BACKDATE_DAYS
  - a business *date* earlier than today requires the app's "*.backdate"
    permission (Admin role bypasses, same as require_permission)
"""

import logging
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_BACKDATE_DAYS = 31


def _local_today() -> date:
    return timezone.localdate()


def _as_datetime(value, *, field_name: str) -> datetime | None:
    """Normalize date/datetime/ISO-string/epoch input to an aware datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time.min)
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValidationError(f"{field_name} is not a valid date/time.")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = float(value)
        if ts > 1e11:  # epoch milliseconds
            ts = ts / 1000.0
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    else:
        raise ValidationError(f"{field_name} has an unsupported type.")

    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def user_has_permission(user, code: str) -> bool:
    """DB-level permission check for service-layer use (no GraphQL info)."""
    if user is None:
        return False
    if user.is_superuser or user.roles.filter(name__iexact="Admin").exists():
        return True
    from employees.models import RolePermission
    return RolePermission.objects.filter(
        role__in=user.roles.all(),
        permission__code=code,
    ).exists()


def validate_business_datetime(
    value,
    *,
    field_name: str,
    user=None,
    permission_code: str | None = None,
) -> tuple[datetime | None, bool]:
    """
    Validate a user-supplied business timestamp.

    Returns (datetime_or_None, is_backdated).
    - None input -> (None, False); caller falls back to timezone.now()
    - future timestamps are rejected
    - timestamps older than MAX_BACKDATE_DAYS are rejected
    - business dates before today require permission_code (when given)
    """
    dt = _as_datetime(value, field_name=field_name)
    if dt is None:
        return None, False

    now = timezone.now()
    today = _local_today()

    if dt > now:
        raise ValidationError(f"{field_name} cannot be in the future.")

    if dt.date() < today - timedelta(days=MAX_BACKDATE_DAYS):
        raise ValidationError(
            f"{field_name} cannot be more than {MAX_BACKDATE_DAYS} days in the past."
        )

    is_backdated = dt.date() < today
    if is_backdated and permission_code and not user_has_permission(user, permission_code):
        raise ValidationError(
            f"Permission denied: {permission_code} (required to backdate {field_name})"
        )

    return dt, is_backdated


def validate_business_date(
    value,
    *,
    field_name: str,
    user=None,
    permission_code: str | None = None,
) -> tuple[date | None, bool]:
    """
    Date-only variant for fields like ExpenseItem.expense_date.
    Returns (date_or_None, is_backdated).
    """
    if value is None:
        return None, False

    if isinstance(value, datetime):
        d = timezone.localtime(value).date() if timezone.is_aware(value) else value.date()
    elif isinstance(value, date):
        d = value
    elif isinstance(value, str):
        try:
            d = date.fromisoformat(value[:10])
        except ValueError:
            raise ValidationError(f"{field_name} is not a valid date.")
    else:
        raise ValidationError(f"{field_name} has an unsupported type.")

    today = _local_today()

    if d > today:
        raise ValidationError(f"{field_name} cannot be in the future.")

    if d < today - timedelta(days=MAX_BACKDATE_DAYS):
        raise ValidationError(
            f"{field_name} cannot be more than {MAX_BACKDATE_DAYS} days in the past."
        )

    is_backdated = d < today
    if is_backdated and permission_code and not user_has_permission(user, permission_code):
        raise ValidationError(
            f"Permission denied: {permission_code} (required to backdate {field_name})"
        )

    return d, is_backdated


def backdated_flag_for(dt: datetime | None) -> bool:
    """True when a stored business datetime falls on a past business date."""
    if dt is None:
        return False
    return dt.date() < _local_today()
