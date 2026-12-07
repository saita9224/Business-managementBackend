# backend/tests/test_backdating.py

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from backend.backdating import (
    MAX_BACKDATE_DAYS,
    validate_business_datetime,
    validate_business_date,
    backdated_flag_for,
)


class TestValidateBusinessDatetime:
    def test_none_returns_defaults(self):
        dt, backdated = validate_business_datetime(None, field_name="occurred_at")
        assert dt is None
        assert backdated is False

    def test_now_is_allowed_without_permission(self):
        dt, backdated = validate_business_datetime(
            timezone.now(), field_name="occurred_at"
        )
        assert dt is not None
        assert backdated is False

    def test_earlier_today_is_allowed(self):
        earlier = timezone.now() - timedelta(hours=3)
        dt, backdated = validate_business_datetime(
            earlier, field_name="occurred_at"
        )
        assert dt == earlier
        assert backdated is False

    def test_future_rejected(self):
        with pytest.raises(ValidationError, match="future"):
            validate_business_datetime(
                timezone.now() + timedelta(hours=1), field_name="occurred_at"
            )

    def test_too_old_rejected(self):
        old = timezone.now() - timedelta(days=MAX_BACKDATE_DAYS + 1)
        with pytest.raises(ValidationError, match="days in the past"):
            validate_business_datetime(old, field_name="occurred_at")

    def test_past_date_requires_permission(self):
        yesterday = timezone.now() - timedelta(days=1)
        with pytest.raises(ValidationError, match="Permission denied"):
            validate_business_datetime(
                yesterday,
                field_name="occurred_at",
                user=None,
                permission_code="pos.backdate",
            )

    def test_past_date_without_permission_code_allowed(self):
        # Internal callers that already validated upstream may omit the code
        yesterday = timezone.now() - timedelta(days=1)
        dt, backdated = validate_business_datetime(
            yesterday, field_name="occurred_at"
        )
        assert dt is not None
        assert backdated is True


class TestValidateBusinessDate:
    def test_none_returns_defaults(self):
        d, backdated = validate_business_date(None, field_name="expense_date")
        assert d is None
        assert backdated is False

    def test_today_allowed(self):
        from datetime import date
        d, backdated = validate_business_date(
            date.today(), field_name="expense_date"
        )
        assert d == date.today()
        assert backdated is False

    def test_future_rejected(self):
        from datetime import date, timedelta as td
        with pytest.raises(ValidationError, match="future"):
            validate_business_date(
                date.today() + td(days=1), field_name="expense_date"
            )

    def test_past_requires_permission(self):
        from datetime import date, timedelta as td
        with pytest.raises(ValidationError, match="Permission denied"):
            validate_business_date(
                date.today() - td(days=1),
                field_name="expense_date",
                user=None,
                permission_code="expenses.backdate",
            )


class TestBackdatedFlagFor:
    def test_none(self):
        assert backdated_flag_for(None) is False

    def test_past(self):
        assert backdated_flag_for(timezone.now() - timedelta(days=1)) is True

    def test_today(self):
        assert backdated_flag_for(timezone.now()) is False
