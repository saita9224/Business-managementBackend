# inventory/services.py

from decimal import Decimal
from datetime import datetime, time

from django.db import transaction
from django.db.models import Sum, Q, DecimalField
from django.db.models.functions import Coalesce
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import (
    Product,
    ProductPackaging,
    StockMovement,
    StockMovementReason,
    StockReconciliation,
)


# ======================================================
# UNIT / PACKAGING CONVERSION
# ======================================================
#
# Product.unit is the canonical BASE unit. Every StockMovement
# quantity is stored in base units. Callers that collect a
# quantity in a packaging (e.g. "2 bales") pass the packaging
# label; to_base_units() converts to base units before the
# movement is created.

def resolve_packaging(
    product: Product,
    packaging_label: str | None,
) -> ProductPackaging | None:
    """
    Returns the ProductPackaging matching the label for this
    product, or None when the label is empty or equals the
    product's base unit (factor 1).
    """
    label = (packaging_label or "").strip()
    if not label:
        return None

    base_unit = (product.unit or "").strip()
    if base_unit and label.lower() == base_unit.lower():
        return None

    try:
        return product.packagings.get(label__iexact=label)
    except ProductPackaging.DoesNotExist:
        raise ValidationError(
            f"Packaging '{label}' not found for product '{product.name}'"
        )


def to_base_units(
    product: Product,
    quantity,
    packaging_label: str | None = None,
) -> Decimal:
    """
    Convert a quantity expressed in a packaging into base units
    (Product.unit). Returns a Decimal quantized to 3 places.
    """
    qty = Decimal(str(quantity))
    packaging = resolve_packaging(product, packaging_label)
    if packaging is None:
        return qty.quantize(Decimal("0.001"))
    return (qty * packaging.quantity_in_base).quantize(Decimal("0.001"))


def _cost_per_base_unit(
    product: Product,
    cost,
    packaging_label: str | None = None,
) -> Decimal:
    """
    Convert a cost expressed in a packaging into cost per base unit.
    `cost` is the price of ONE packaging unit; the result is the price
    of one Product.unit base unit.
    """
    cost_dec = Decimal(str(cost))
    if cost_dec <= 0:
        raise ValidationError("Cost must be greater than zero")

    packaging = resolve_packaging(product, packaging_label)
    if packaging is None:
        return cost_dec.quantize(Decimal("0.01"))
    return (cost_dec / packaging.quantity_in_base).quantize(Decimal("0.01"))


# ======================================================
# PACKAGING MANAGEMENT
# ======================================================

def create_product_packaging(
    *,
    product: Product,
    label: str,
    quantity_in_base,
    is_purchase_unit: bool = False,
    is_sale_unit: bool = False,
    client_id: str | None = None,
) -> ProductPackaging:
    label = (label or "").strip()
    if not label:
        raise ValidationError("Packaging label is required")

    factor = Decimal(str(quantity_in_base))
    if factor <= 0:
        raise ValidationError("quantity_in_base must be greater than zero")

    base_unit = (product.unit or "").strip()
    if base_unit and label.lower() == base_unit.lower():
        raise ValidationError(
            f"'{label}' is the product's base unit; no packaging needed"
        )

    packaging, _ = ProductPackaging.objects.update_or_create(
        product=product,
        label__iexact=label,
        defaults={
            "label": label,
            "quantity_in_base": factor,
            "is_purchase_unit": is_purchase_unit,
            "is_sale_unit": is_sale_unit,
            "client_id": client_id,
        },
    )
    return packaging


def delete_product_packaging(*, packaging_id: int) -> bool:
    try:
        packaging = ProductPackaging.objects.get(pk=packaging_id)
    except ProductPackaging.DoesNotExist:
        raise ValidationError("Packaging not found")
    packaging.delete()
    return True


# ======================================================
# INTERNAL HELPERS
# ======================================================

def _validate_quantity(quantity: float):
    if quantity is None or quantity <= 0:
        raise ValidationError("Quantity must be greater than zero")


def _validate_user(user, field_name: str):
    if user is None:
        raise ValidationError(f"{field_name} user is required")


def _validate_reason(reason: str | StockMovementReason):
    """
    Validate reason - supports both old string codes and new StockMovementReason objects.
    Returns the StockMovementReason object.
    """
    if isinstance(reason, StockMovementReason):
        if not reason.is_active:
            raise ValidationError(f"Reason '{reason.code}' is inactive")
        return reason
    
    # Legacy string reason support
    try:
        reason_obj = StockMovementReason.objects.get(code=reason, is_active=True)
        return reason_obj
    except StockMovementReason.DoesNotExist:
        raise ValidationError(f"Invalid stock reason: {reason}")


def _validate_verification(reason_obj: StockMovementReason, performed_by):
    """
    If the reason requires verification, the acting employee must
    hold the reason's verification_permission code (Admin role
    bypasses, same as require_permission).
    """
    if not reason_obj.requires_verification:
        return
    code = (reason_obj.verification_permission or "").strip()
    if not code:
        raise ValidationError(
            f"Reason '{reason_obj.code}' requires verification but has no "
            "verification permission configured"
        )
    from backend.backdating import user_has_permission
    if not user_has_permission(performed_by, code):
        raise ValidationError(
            f"Reason '{reason_obj.code}' requires permission '{code}'"
        )


def get_system_reason(code: str) -> StockMovementReason:
    """
    Fetch a system stock movement reason by code.
    Raises ValidationError (not DoesNotExist) if the reason is missing,
    so callers surface a clean error instead of a 500.
    """
    try:
        return StockMovementReason.objects.get(code=code)
    except StockMovementReason.DoesNotExist:
        raise ValidationError(
            f"Stock movement reason '{code}' is not configured for this business"
        )


def apply_purchase_cost(
    *,
    product: Product,
    base_quantity,
    total_cost,
) -> None:
    """
    Weighted-average update of Product.cost_per_unit from a purchase.

    new_cost = (old_stock * old_cost + purchase_cost) / (old_stock + purchase_qty)

    Must be called BEFORE the purchase StockMovement is created, because
    product.current_stock is derived from movements. When there is no
    prior stock (or no prior cost), the purchase cost becomes the cost.
    """
    base_quantity = Decimal(str(base_quantity))
    total_cost = Decimal(str(total_cost))
    if base_quantity <= 0 or total_cost <= 0:
        return

    old_stock = product.current_stock
    old_cost = product.cost_per_unit

    if old_stock <= 0 or old_cost is None:
        new_cost = total_cost / base_quantity
    else:
        new_cost = (
            (old_stock * old_cost + total_cost)
            / (old_stock + base_quantity)
        )

    product.cost_per_unit = new_cost.quantize(Decimal("0.01"))
    product.cost_generated = False
    product.save(update_fields=["cost_per_unit", "cost_generated", "updated_at"])


def update_product_cost(
    *,
    product: Product,
    cost_per_unit,
    cost_packaging: str | None = None,
) -> Product:
    """
    Set Product.cost_per_unit manually.

    `cost_per_unit` is the cost of one unit in `cost_packaging` (or the
    product's base unit when no packaging is given). The stored value is
    always per base unit so COGS math stays consistent.
    """
    product.cost_per_unit = _cost_per_base_unit(
        product,
        cost_per_unit,
        cost_packaging,
    )
    product.cost_generated = False
    product.save(update_fields=["cost_per_unit", "cost_generated", "updated_at"])
    return product


# ======================================================
# STOCK IN
# ======================================================

@transaction.atomic
def add_stock(
    *,
    product:            Product,
    quantity:           float,
    reason:             str | StockMovementReason,
    performed_by,
    expense_item_id:    int | None = None,
    funded_by_business: bool = True,
    group_id:           str | None = None,
    notes:              str | None = None,
    client_id:          str | None = None,
    packaging:          str | None = None,
    balance_return_for: StockMovementReason | None = None,
    occurred_at=None,
) -> tuple[StockMovement, bool]:

    if client_id:
        existing = StockMovement.objects.filter(client_id=client_id).first()
        if existing:
            return existing, False

    _validate_quantity(quantity)
    _validate_user(performed_by, "performed_by")
    reason_obj = _validate_reason(reason)

    # Validate direction using reason's applies_to_in flag
    if not reason_obj.applies_to_in:
        raise ValidationError(
            f"Reason '{reason_obj.code}' cannot be used for stock IN"
        )

    _validate_verification(reason_obj, performed_by)

    if balance_return_for is not None:
        if not isinstance(balance_return_for, StockMovementReason):
            raise ValidationError(
                "balance_return_for must be a stock movement reason"
            )
        if not balance_return_for.is_active:
            raise ValidationError(
                f"Reason '{balance_return_for.code}' is inactive"
            )
        if not balance_return_for.is_sale_related or not balance_return_for.applies_to_out:
            raise ValidationError(
                "balance_return_for must be a sale-related OUT reason"
            )

    # Validate expense requirement
    if reason_obj.requires_expense and expense_item_id is None:
        raise ValidationError(
            f"Reason '{reason_obj.code}' requires an expense item"
        )

    # Legacy validation for backward compatibility
    if reason_obj.code == StockMovement.PURCHASE and funded_by_business and expense_item_id is None:
        raise ValidationError(
            "Business-funded purchases must be linked to an expense item"
        )

    expense_item = None
    if expense_item_id is not None:
        from expenses.models import ExpenseItem
        try:
            expense_item = ExpenseItem.objects.get(pk=expense_item_id)
        except ExpenseItem.DoesNotExist:
            raise ValidationError(
                f"Expense item with ID {expense_item_id} does not exist"
            )

    base_quantity = to_base_units(product, quantity, packaging)

    if expense_item is not None and reason_obj.code == StockMovement.PURCHASE:
        apply_purchase_cost(
            product=product,
            base_quantity=base_quantity,
            total_cost=expense_item.unit_price * Decimal(str(quantity)),
        )

    from backend.backdating import validate_business_datetime
    occurred_dt, is_backdated = validate_business_datetime(
        occurred_at,
        field_name="occurred_at",
        user=performed_by,
        permission_code="inventory.backdate",
    )

    movement = StockMovement.objects.create(
        product=product,
        quantity=base_quantity,
        movement_type=StockMovement.IN,
        reason=reason_obj,
        reason_code=reason_obj.code,  # Keep for backward compatibility
        expense_item=expense_item,
        funded_by_business=funded_by_business,
        performed_by=performed_by,
        group_id=group_id,
        notes=notes,
        client_id=client_id,
        balance_return_for=balance_return_for,
        occurred_at=occurred_dt or timezone.now(),
        is_backdated=is_backdated,
    )
    return movement, True


# ======================================================
# STOCK OUT
# ======================================================

@transaction.atomic
def remove_stock(
    *,
    product:      Product,
    quantity:     float,
    reason:       str | StockMovementReason,
    performed_by,
    group_id:     str | None = None,
    notes:        str | None = None,
    client_id:    str | None = None,
    packaging:    str | None = None,
    available_stock=None,
    occurred_at=None,
) -> tuple[StockMovement, bool]:

    if client_id:
        existing = StockMovement.objects.filter(client_id=client_id).first()
        if existing:
            return existing, False

    _validate_quantity(quantity)
    _validate_user(performed_by, "performed_by")
    reason_obj = _validate_reason(reason)

    # Validate direction using reason's applies_to_out flag
    if not reason_obj.applies_to_out:
        raise ValidationError(
            f"Reason '{reason_obj.code}' cannot be used for stock OUT"
        )

    _validate_verification(reason_obj, performed_by)

    base_quantity = to_base_units(product, quantity, packaging)

    if available_stock is None:
        available_stock = product.current_stock
    if available_stock < base_quantity:
        raise ValidationError(
            f"Insufficient stock. Available: {available_stock}"
        )

    from backend.backdating import validate_business_datetime
    occurred_dt, is_backdated = validate_business_datetime(
        occurred_at,
        field_name="occurred_at",
        user=performed_by,
        permission_code="inventory.backdate",
    )

    movement = StockMovement.objects.create(
        product=product,
        quantity=base_quantity,
        movement_type=StockMovement.OUT,
        reason=reason_obj,
        reason_code=reason_obj.code,  # Keep for backward compatibility
        performed_by=performed_by,
        group_id=group_id,
        notes=notes,
        client_id=client_id,
        occurred_at=occurred_dt or timezone.now(),
        is_backdated=is_backdated,
    )
    return movement, True


# ======================================================
# ADD STOCK FROM EXPENSE — ATOMIC
# ======================================================

@transaction.atomic
def add_stock_from_expense(
    *,
    product_id:      int,
    quantity:        float,
    expense_item_id: int,
    performed_by,
    client_id: str | None = None,
    packaging: str | None = None,
) -> StockMovement:

    from expenses.models import ExpenseItem

    _validate_quantity(quantity)
    _validate_user(performed_by, "performed_by")

    try:
        product = Product.objects.get(pk=product_id)
    except Product.DoesNotExist:
        raise ValidationError(f"Product with ID {product_id} does not exist")

    try:
        expense_item = ExpenseItem.objects.get(pk=expense_item_id)
    except ExpenseItem.DoesNotExist:
        raise ValidationError(
            f"Expense item with ID {expense_item_id} does not exist"
        )

    if client_id:
        existing = StockMovement.objects.filter(client_id=client_id).first()
        if existing:
            return existing
    # Get PURCHASE reason
    purchase_reason = get_system_reason(StockMovement.PURCHASE)

    base_quantity = to_base_units(product, quantity, packaging)
    apply_purchase_cost(
        product=product,
        base_quantity=base_quantity,
        total_cost=expense_item.unit_price * Decimal(str(quantity)),
    )

    return StockMovement.objects.create(
        product=product,
        quantity=base_quantity,
        movement_type=StockMovement.IN,
        reason=purchase_reason,
        reason_code=purchase_reason.code,
        expense_item=expense_item,
        funded_by_business=True,
        performed_by=performed_by,
        client_id=client_id,
        notes=f"Stock added from expense #{expense_item_id}",
        occurred_at=timezone.make_aware(
            datetime.combine(expense_item.expense_date, time.min),
            timezone.get_current_timezone(),
        ),
        is_backdated=expense_item.is_backdated,
    )


# ======================================================
# CREATE PRODUCT STANDALONE (no stock)
# category is now a Category instance, not a string
# ======================================================

def create_product(
    *,
    name:                str,
    unit:                str,
    category=None,
    auto_deduct_on_sale: bool = False,
    reorder_level=None,
    cost_per_unit=None,
    cost_packaging: str | None = None,
) -> tuple:

    name = (name or "").strip()
    if not name:
        raise ValidationError("Product name is required")

    product, created = Product.objects.get_or_create(
        name__iexact=name,
        defaults={
            "name":                name,
            "unit":                unit,
            "category":            category,
            "auto_deduct_on_sale": auto_deduct_on_sale,
            "reorder_level":       reorder_level,
        },
    )

    if cost_per_unit is not None and (created or product.cost_per_unit is None):
        update_product_cost(
            product=product,
            cost_per_unit=cost_per_unit,
            cost_packaging=cost_packaging,
        )

    return product, created


# ======================================================
# CREATE PRODUCT WITH INITIAL STOCK — ATOMIC
# category is now a Category instance, not a string
# ======================================================

@transaction.atomic
def create_product_with_stock(
    *,
    name:                str,
    unit:                str,
    category=None,
    quantity:            float,
    expense_item_id:     int,
    performed_by,
    auto_deduct_on_sale: bool = False,
    packaging:           str | None = None,
    reorder_level=None,
) -> dict:

    from expenses.models import ExpenseItem

    _validate_quantity(quantity)
    _validate_user(performed_by, "performed_by")

    name = (name or "").strip()
    if not name:
        raise ValidationError("Product name is required")

    try:
        expense_item = ExpenseItem.objects.get(pk=expense_item_id)
    except ExpenseItem.DoesNotExist:
        raise ValidationError(
            f"Expense item with ID {expense_item_id} does not exist"
        )

    product, created = Product.objects.get_or_create(
        name__iexact=name,
        defaults={
            "name":                name,
            "unit":                unit,
            "category":            category,
            "auto_deduct_on_sale": auto_deduct_on_sale,
            "reorder_level":       reorder_level,
        },
    )

    # Get PURCHASE reason
    purchase_reason = get_system_reason(StockMovement.PURCHASE)

    base_quantity = to_base_units(product, quantity, packaging)
    apply_purchase_cost(
        product=product,
        base_quantity=base_quantity,
        total_cost=expense_item.unit_price * Decimal(str(quantity)),
    )

    movement = StockMovement.objects.create(
        product=product,
        quantity=base_quantity,
        movement_type=StockMovement.IN,
        reason=purchase_reason,
        reason_code=purchase_reason.code,
        expense_item=expense_item,
        funded_by_business=True,
        performed_by=performed_by,
        notes=f"Initial stock from expense #{expense_item_id}",
    )

    return {"product": product, "movement": movement, "created": created}


# ======================================================
# APPROVE RECONCILIATION
# ======================================================

@transaction.atomic
def approve_reconciliation(
    *,
    reconciliation: StockReconciliation,
    approved_by,
) -> StockMovement | None:

    if reconciliation.status != StockReconciliation.PENDING:
        raise ValidationError("Only pending reconciliations can be approved")

    _validate_user(approved_by, "approved_by")

    reconciliation.status      = StockReconciliation.APPROVED
    reconciliation.approved_by = approved_by
    reconciliation.approved_at = timezone.now()
    reconciliation.save(update_fields=["status", "approved_by", "approved_at"])

    if reconciliation.difference == 0:
        return None

    movement_type = (
        StockMovement.IN
        if reconciliation.difference > 0
        else StockMovement.OUT
    )

    # Get ADJUSTMENT reason
    adjustment_reason = get_system_reason(StockMovement.ADJUSTMENT)

    # Carry the count's business timestamp onto the adjustment so a
    # backdated count produces a backdated adjustment. The backdate
    # permission was already enforced at submit time.
    return StockMovement.objects.create(
        product=reconciliation.product,
        quantity=abs(reconciliation.difference),
        movement_type=movement_type,
        reason=adjustment_reason,
        reason_code=adjustment_reason.code,
        funded_by_business=False,
        performed_by=approved_by,
        group_id=f"recon-{reconciliation.id}",
        notes="Stock reconciliation adjustment",
        occurred_at=reconciliation.occurred_at,
        is_backdated=reconciliation.is_backdated,
    )


# ======================================================
# REJECT RECONCILIATION
# ======================================================

@transaction.atomic
def reject_reconciliation(
    *,
    reconciliation: StockReconciliation,
    approved_by,
    notes: str | None = None,
) -> StockReconciliation:

    if reconciliation.status != StockReconciliation.PENDING:
        raise ValidationError("Only pending reconciliations can be rejected")

    _validate_user(approved_by, "approved_by")

    reconciliation.status      = StockReconciliation.REJECTED
    reconciliation.approved_by = approved_by
    reconciliation.approved_at = timezone.now()
    reconciliation.notes       = notes
    reconciliation.save(update_fields=[
        "status", "approved_by", "approved_at", "notes",
    ])

    return reconciliation


# ======================================================
# SUBMIT STOCK RECONCILIATION (BULK)
# ======================================================

@transaction.atomic
def submit_reconciliation(
    *,
    counts:       list[dict],
    counted_by,
    occurred_at=None,
) -> tuple[list[StockReconciliation], bool]:
    """
    Create PENDING reconciliations for a stock count.

    Each count entry may carry a `client_id` (UUID string) for offline
    idempotency — entries whose client_id already exists are skipped.
    `occurred_at` is the business timestamp of the count; backdating is
    validated against the counted_by user's inventory.backdate permission.

    Returns (reconciliations, created) where reconciliations includes
    both pre-existing (duplicate) and newly created rows, and created is
    True when at least one new row was inserted.
    """

    _validate_user(counted_by, "counted_by")

    if not counts:
        raise ValidationError("No counts provided")

    from backend.backdating import validate_business_datetime
    occurred_dt, is_backdated = validate_business_datetime(
        occurred_at,
        field_name="occurred_at",
        user=counted_by,
        permission_code="inventory.backdate",
    )
    occurred_dt = occurred_dt or timezone.now()

    # Idempotency: skip entries whose client_id was already submitted.
    client_ids = [
        str(c["client_id"]) for c in counts if c.get("client_id")
    ]
    existing_map = {}
    if client_ids:
        existing_map = {
            str(r.client_id): r
            for r in StockReconciliation.objects.filter(
                client_id__in=client_ids
            )
        }

    new_counts = [
        c for c in counts
        if not (c.get("client_id") and str(c["client_id"]) in existing_map)
    ]
    created = bool(new_counts)

    product_ids  = [c["product_id"] for c in counts]
    products_map = {
        p.id: p
        for p in Product.objects.filter(pk__in=product_ids)
    }

    # Batch stock levels — product.current_stock runs an aggregate
    # query per product (N+1). One grouped query instead.
    stock_rows = (
        StockMovement.objects
        .filter(product_id__in=product_ids)
        .values("product_id")
        .annotate(
            total_in=Coalesce(
                Sum("quantity", filter=Q(movement_type=StockMovement.IN)),
                Decimal("0"), output_field=DecimalField(),
            ),
            total_out=Coalesce(
                Sum("quantity", filter=Q(movement_type=StockMovement.OUT)),
                Decimal("0"), output_field=DecimalField(),
            ),
        )
    )
    stock_map = {
        row["product_id"]: float(row["total_in"] - row["total_out"])
        for row in stock_rows
    }

    reconciliations = []
    for entry in new_counts:
        pid         = entry["product_id"]
        counted_qty = entry["counted_quantity"]

        if counted_qty < 0:
            raise ValidationError(
                f"Counted quantity cannot be negative for product {pid}"
            )

        product = products_map.get(pid)
        if not product:
            raise ValidationError(f"Product with ID {pid} not found")

        system_qty = stock_map.get(pid, 0.0)
        difference = counted_qty - system_qty

        reconciliations.append(
            StockReconciliation(
                product=product,
                system_quantity=system_qty,
                counted_quantity=counted_qty,
                difference=difference,
                status=StockReconciliation.PENDING,
                counted_by=counted_by,
                occurred_at=occurred_dt,
                is_backdated=is_backdated,
                client_id=entry.get("client_id") or None,
            )
        )

    StockReconciliation.objects.bulk_create(reconciliations)

    # Return existing duplicates alongside new rows so callers get the
    # full set of reconciliations for the submitted client_ids.
    return list(existing_map.values()) + reconciliations, created
