# sync/tests/test_stock_count_sync.py

import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone
from django_tenants.utils import schema_context

from employees.models import Employee
from inventory.models import Product, StockReconciliation
from inventory.services import submit_reconciliation
from sync.handlers import handle_add_stock, handle_submit_stock_count
from sync.pull import serialize_stock_movement, serialize_stock_reconciliation
from sync.registry import SYNC_MUTATION_REGISTRY
from sync.types import SyncMutationTypeEnum


def test_submit_stock_count_registered():
    entry = SYNC_MUTATION_REGISTRY[SyncMutationTypeEnum.SUBMIT_STOCK_COUNT]
    assert entry["permission"] == "inventory.stock.adjust"
    assert entry["handler"] is handle_submit_stock_count


def test_submit_stock_count_requires_counts():
    with pytest.raises(ValidationError):
        handle_submit_stock_count(MagicMock(), {}, str(uuid.uuid4()))


@patch("sync.handlers.svc_submit_reconciliation")
@patch("sync.handlers._resolve")
def test_submit_stock_count_handler_maps_payload(mock_resolve, mock_service):
    product = MagicMock()
    product.id = 42
    mock_resolve.return_value = product

    recon = MagicMock()
    recon.id = 7
    recon.product_id = 42
    recon.counted_quantity = 10.0
    recon.system_quantity = 8.0
    recon.difference = 2.0
    recon.status = "PENDING"
    recon.client_id = uuid.uuid4()
    mock_service.return_value = ([recon], True)

    created, payload = handle_submit_stock_count(
        MagicMock(),
        {
            "counts": [
                {
                    "product_client_id": str(uuid.uuid4()),
                    "counted_quantity": 10,
                    "client_id": str(uuid.uuid4()),
                }
            ],
            "occurred_at": "2026-12-19T10:00:00+00:00",
        },
        str(uuid.uuid4()),
    )

    assert created is True
    assert payload["reconciliations"][0]["reconciliation_id"] == 7
    assert payload["reconciliations"][0]["difference"] == 2.0

    call_kwargs = mock_service.call_args.kwargs
    assert call_kwargs["counts"][0]["product_id"] == 42
    assert call_kwargs["occurred_at"] == "2026-12-19T10:00:00+00:00"


@patch("sync.handlers.svc_add_stock")
@patch("sync.handlers._resolve")
def test_add_stock_sync_passes_balance_return_for(mock_resolve, mock_add_stock):
    product = MagicMock()
    reason_obj = MagicMock()

    def resolve(model, value):
        return {
            "Product": product,
            "StockMovementReason": reason_obj,
        }.get(getattr(model, "__name__", ""))

    mock_resolve.side_effect = resolve
    movement = MagicMock()
    movement.id = 1
    movement.movement_type = "IN"
    movement.quantity = 5
    mock_add_stock.return_value = (movement, True)

    created, _payload = handle_add_stock(
        MagicMock(),
        {
            "product_id": 1,
            "quantity": 5,
            "reason": "KITCHEN_RETURN",
            "funded_by_business": False,
            "balance_return_for_reason_id": 7,
        },
        str(uuid.uuid4()),
    )

    assert created is True
    assert mock_add_stock.call_args.kwargs["balance_return_for"] is reason_obj


@patch("sync.handlers.svc_add_stock")
@patch("sync.handlers._resolve")
def test_add_stock_sync_without_balance_return(mock_resolve, mock_add_stock):
    product = MagicMock()
    mock_resolve.return_value = product
    movement = MagicMock()
    movement.id = 1
    movement.movement_type = "IN"
    movement.quantity = 5
    mock_add_stock.return_value = (movement, True)

    handle_add_stock(
        MagicMock(),
        {"product_id": 1, "quantity": 5, "reason": "ADJUSTMENT"},
        str(uuid.uuid4()),
    )

    assert mock_add_stock.call_args.kwargs["balance_return_for"] is None


@pytest.mark.django_db(transaction=True)
def test_submit_reconciliation_offline_idempotent(tenant_schema):
    with schema_context(tenant_schema.schema_name):
        employee = Employee.objects.create_user(
            email="counter@example.test",
            password="test-password",
            name="Counter Staff",
        )
        product = Product.objects.create(name="Flour", unit="kg")
        entry_client_id = str(uuid.uuid4())
        counts = [
            {
                "product_id": product.id,
                "counted_quantity": 10,
                "client_id": entry_client_id,
            }
        ]

        rows, created = submit_reconciliation(
            counts=counts, counted_by=employee
        )
        assert created is True
        assert len(rows) == 1
        assert str(rows[0].client_id) == entry_client_id
        assert rows[0].status == StockReconciliation.PENDING
        assert rows[0].system_quantity == 0.0
        assert rows[0].difference == 10.0

        # Replay — same client_id must not duplicate
        rows2, created2 = submit_reconciliation(
            counts=counts, counted_by=employee
        )
        assert created2 is False
        assert StockReconciliation.objects.count() == 1
        assert rows2[0].pk == rows[0].pk


@pytest.mark.django_db(transaction=True)
def test_submit_reconciliation_backdate_requires_permission(tenant_schema):
    with schema_context(tenant_schema.schema_name):
        employee = Employee.objects.create_user(
            email="counter2@example.test",
            password="test-password",
            name="Counter Staff",
        )
        product = Product.objects.create(name="Sugar", unit="kg")
        yesterday = timezone.now() - timedelta(days=1)

        with pytest.raises(ValidationError):
            submit_reconciliation(
                counts=[{"product_id": product.id, "counted_quantity": 5}],
                counted_by=employee,
                occurred_at=yesterday,
            )

        # Same-day occurred_at is fine and not flagged backdated
        rows, created = submit_reconciliation(
            counts=[{"product_id": product.id, "counted_quantity": 5}],
            counted_by=employee,
            occurred_at=timezone.now(),
        )
        assert created is True
        assert rows[0].is_backdated is False


def test_serialize_stock_reconciliation_fields():
    sr = SimpleNamespace(
        id=1,
        client_id=uuid.uuid4(),
        product_id=5,
        system_quantity=8.0,
        counted_quantity=10.0,
        difference=2.0,
        status="PENDING",
        counted_by_id=3,
        counted_at=None,
        occurred_at=None,
        is_backdated=False,
        approved_by_id=None,
        approved_at=None,
        notes=None,
        updated_at=None,
    )
    data = serialize_stock_reconciliation(sr)
    assert data["client_id"] == str(sr.client_id)
    assert data["product_id"] == "5"
    assert data["status"] == "PENDING"
    assert data["is_backdated"] is False


def test_serialize_stock_movement_includes_balance_return():
    sm = SimpleNamespace(
        id=1,
        client_id=None,
        product_id=5,
        quantity=2.0,
        movement_type="IN",
        reason_code="KITCHEN_RETURN",
        balance_return_for_id=9,
        notes=None,
        occurred_at=None,
        is_backdated=False,
        created_at=None,
    )
    data = serialize_stock_movement(sm)
    assert data["balance_return_for_reason_id"] == "9"
