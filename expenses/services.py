# expenses/services.py

from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, time
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.db.models import Sum
from django.utils import timezone

from .models import Supplier, ExpenseItem, ExpensePayment
from .utils import to_decimal
from inventory.models import Product


# --------------------------------------------------
# SUPPLIER SERVICES
# --------------------------------------------------

def create_supplier(name: str) -> Supplier:
    name = (name or "").strip()
    if not name:
        raise ValidationError("Supplier name is required.")
    supplier = Supplier(name=name.title())
    supplier.full_clean()
    supplier.save()
    return supplier


def update_supplier(supplier_id: int, name: str) -> Supplier:
    supplier = get_object_or_404(Supplier, id=supplier_id)
    name = (name or "").strip()
    if not name:
        raise ValidationError("Supplier name is required.")
    supplier.name = name.title()
    supplier.full_clean()
    supplier.save()
    return supplier


def delete_supplier(supplier_id: int) -> bool:
    supplier = get_object_or_404(Supplier, id=supplier_id)
    supplier.delete()
    return True


# --------------------------------------------------
# HELPER RESOLUTION FUNCTIONS
# --------------------------------------------------

def resolve_supplier(
    supplier_id: int | None,
    supplier_name: str | None,
) -> Supplier | None:
    if supplier_id:
        supplier = Supplier.objects.filter(id=supplier_id).first()
        if not supplier:
            raise ValidationError("Supplier with given ID does not exist.")
        return supplier

    if supplier_name:
        cleaned = supplier_name.strip()
        if not cleaned:
            raise ValidationError("Supplier name cannot be empty.")
        supplier, _ = Supplier.objects.get_or_create(name=cleaned.title())
        return supplier

    return None


def resolve_product(product_id: int | None) -> Product | None:
    if not product_id:
        return None
    try:
        return Product.objects.filter(id=int(product_id)).first()
    except (TypeError, ValueError):
        return Product.objects.filter(client_id=str(product_id)).first()


# --------------------------------------------------
# MATCH PRODUCT BY ITEM NAME
# --------------------------------------------------

def match_product_by_name(item_name: str) -> Product | None:
    """
    Case-insensitive lookup of an inventory product by name.
    Returns the product if found, None otherwise.
    Used to prompt the frontend to add stock after an expense is created.
    """
    return Product.objects.filter(
        name__iexact=item_name.strip()
    ).first()


# --------------------------------------------------
# EXPENSE CREATION
# --------------------------------------------------

@transaction.atomic
def create_expense_item(
    supplier_id: int | None,
    supplier_name: str | None,
    product_id: int | None,
    item_name: str,
    unit_price: Decimal | float | str,
    quantity: Decimal | float | str,
    client_id: str | None = None,
    inventory_action: str | None = None,
    inventory_product_id: int | None = None,
    product_name: str | None = None,
    product_unit: str | None = None,
    category_id: int | None = None,
    auto_deduct_on_sale: bool = False,
    product_client_id: str | None = None,
    initial_payment: Decimal | float | str | None = None,
    initial_payment_method: str | None = None,
    initial_payment_reference: str | None = None,
    initial_payment_pos_session=None,
    performed_by=None,
    packaging: str | None = None,
    expense_date=None,
) -> dict:
    """
    Create an expense item.

    Returns a dict with:
    - expense: the ExpenseItem
    - matched_product: an inventory Product if item_name matches one, else None
    - created: bool indicating whether a new record was created or existing duplicate was returned
    """
    if client_id:
        existing = ExpenseItem.objects.filter(client_id=client_id).first()
        if existing:
            return {
                "expense": existing,
                "matched_product": match_product_by_name(existing.item_name),
                "created": False,
            }

    supplier = resolve_supplier(supplier_id, supplier_name)
    from inventory.models import Category, StockMovement

    action = (inventory_action or "NONE").upper()
    product = resolve_product(inventory_product_id or product_id)
    if action == "ADD_EXISTING":
        product = product or match_product_by_name(item_name)
        if not product:
            raise ValidationError("Selected inventory product was not found")
    elif action == "CREATE_PRODUCT":
        cleaned_product_name = (product_name or item_name or "").strip()
        if not cleaned_product_name:
            raise ValidationError("Product name is required")
        category = Category.objects.filter(pk=category_id).first() if category_id else None
        product, _ = Product.objects.get_or_create(
            name__iexact=cleaned_product_name,
            defaults={
                "name": cleaned_product_name,
                "unit": product_unit or "pcs",
                "category": category,
                "auto_deduct_on_sale": auto_deduct_on_sale,
                "client_id": product_client_id,
            },
        )
        if product_client_id and product.client_id is None:
            product.client_id = product_client_id
            product.save(update_fields=["client_id"])
    elif action != "NONE":
        raise ValidationError("inventory_action must be NONE, ADD_EXISTING, or CREATE_PRODUCT")

    unit_price = to_decimal(unit_price, "unit_price")
    quantity = to_decimal(quantity, "quantity")

    cleaned_item = (item_name or "").strip()

    if not cleaned_item:
        raise ValidationError("Item name is required.")
    if quantity <= 0:
        raise ValidationError("Quantity must be greater than zero.")
    if unit_price <= 0:
        raise ValidationError("Unit price must be greater than zero.")

    total_price = (quantity * unit_price).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )

    from backend.backdating import validate_business_date
    expense_d, expense_backdated = validate_business_date(
        expense_date,
        field_name="expense_date",
        user=performed_by,
        permission_code="expenses.backdate",
    )

    expense = ExpenseItem(
        supplier=supplier,
        related_product=product,
        item_name=cleaned_item,
        quantity=quantity,
        unit_price=unit_price,
        total_price=total_price,
        client_id=client_id,
        expense_date=expense_d or timezone.localdate(),
        is_backdated=expense_backdated,
    )
    expense.full_clean()
    expense.save()

    if initial_payment is not None and to_decimal(initial_payment, "amount_paid") > 0:
        # Initial payment inherits the expense's business date (start of day)
        # so cash reports file it under the same period as the expense.
        initial_paid_at = None
        if expense_d is not None:
            initial_paid_at = timezone.make_aware(
                datetime.combine(expense_d, time.min),
                timezone.get_current_timezone(),
            )
        record_payment(
            expense_id=expense.id,
            amount=initial_payment,
            paid_by=performed_by,
            method=initial_payment_method,
            reference=initial_payment_reference,
            pos_session=initial_payment_pos_session,
            paid_at=initial_paid_at,
        )

    # 👇 Check if item_name matches an existing inventory product
    matched_product = match_product_by_name(cleaned_item)
    if action in {"ADD_EXISTING", "CREATE_PRODUCT"}:
        from inventory.services import (
            to_base_units,
            get_system_reason,
            apply_purchase_cost,
        )

        # Get PURCHASE reason
        purchase_reason = get_system_reason(StockMovement.PURCHASE)

        base_quantity = to_base_units(product, quantity, packaging)
        apply_purchase_cost(
            product=product,
            base_quantity=base_quantity,
            total_cost=expense.total_price,
        )

        StockMovement.objects.create(
            product=product,
            quantity=base_quantity,
            movement_type=StockMovement.IN,
            reason=purchase_reason,
            reason_code=purchase_reason.code,
            expense_item=expense,
            funded_by_business=True,
            performed_by=performed_by,
            occurred_at=timezone.make_aware(
                datetime.combine(expense.expense_date, time.min),
                timezone.get_current_timezone(),
            ),
            is_backdated=expense.is_backdated,
        )
        matched_product = product

    return {
        "expense": expense,
        "matched_product": matched_product,
        "created": True,
    }


# --------------------------------------------------
# PAYMENT RECORDING
# --------------------------------------------------

@transaction.atomic
def record_payment(
    expense_id: int,
    amount: Decimal | float | str,
    *,
    client_id: str | None = None,
    paid_by=None,
    method: str | None = None,
    reference: str | None = None,
    pos_session=None,
    paid_at=None,
) -> dict:
    if client_id:
        existing = (
            ExpensePayment.objects
            .select_related("expense")
            .filter(client_id=client_id)
            .first()
        )
        if existing:
            expense = existing.expense
            paid_total = (
                expense.payments.aggregate(total=Sum("amount")).get("total")
                or Decimal("0.00")
            )
            balance = expense.total_price - Decimal(str(paid_total))
            return {
                "expense": expense,
                "payment": existing,
                "created": False,
                "amount_paid": Decimal(str(paid_total)),
                "balance": balance,
                "is_fully_paid": balance <= Decimal("0.00"),
            }

    amount = to_decimal(amount, "amount")

    if amount <= 0:
        raise ValidationError("Payment amount must be greater than zero.")

    normalized_method = method.strip().upper() if isinstance(method, str) and method.strip() else None
    valid_methods = {choice[0] for choice in ExpensePayment.PAYMENT_METHODS}
    if normalized_method and normalized_method not in valid_methods:
        raise ValidationError(f"Invalid payment method: {normalized_method}")

    try:
        expense = (
            ExpenseItem.objects
            .select_for_update()
            .get(pk=expense_id)
        )
    except ExpenseItem.DoesNotExist:
        raise ValidationError("Expense not found.")

    from backend.backdating import validate_business_datetime
    paid_dt, payment_backdated = validate_business_datetime(
        paid_at,
        field_name="paid_at",
        user=paid_by,
        permission_code="expenses.backdate",
    )

    payment = ExpensePayment(
        expense=expense,
        amount=amount,
        client_id=client_id,
        paid_by=paid_by,
        method=normalized_method,
        reference=(reference or "").strip() or None,
        pos_session=pos_session,
        paid_at=paid_dt or timezone.now(),
        is_backdated=payment_backdated,
    )
    payment.full_clean()
    payment.save()

    if normalized_method == ExpensePayment.CASH:
        from POS.models import CashMovement
        CashMovement.objects.create(
            pos_session=pos_session,
            recorded_by=paid_by,
            direction=CashMovement.OUT,
            category=CashMovement.SUPPLIER_PAYMENT,
            amount=amount,
            method=CashMovement.CASH,
            reference=payment.reference,
            notes=f"Supplier/expense payment: {expense.item_name}",
            occurred_at=payment.paid_at,
            is_backdated=payment.is_backdated,
            expense_payment=payment,
        )

    paid_total = (
        expense.payments.aggregate(total=Sum("amount")).get("total")
        or Decimal("0.00")
    )
    balance = expense.total_price - Decimal(str(paid_total))

    return {
        "expense": expense,
        "payment": payment,
        "created": True,
        "amount_paid": Decimal(str(paid_total)),
        "balance": balance,
        "is_fully_paid": balance <= Decimal("0.00"),
    }


# --------------------------------------------------
# EXPENSE QUERIES
# --------------------------------------------------

def list_expenses_by_supplier(supplier_id: int):
    return (
        ExpenseItem.objects
        .filter(supplier_id=supplier_id)
        .select_related("supplier", "related_product")
        .order_by("-created_at")
    )


def list_expenses_by_item_name(item_name: str):
    return (
        ExpenseItem.objects
        .filter(item_name__icontains=item_name)
        .select_related("supplier", "related_product")
        .order_by("-created_at")
    )


def list_expenses_by_product(product_id: int):
    return (
        ExpenseItem.objects
        .filter(related_product_id=product_id)
        .select_related("supplier", "related_product")
        .order_by("-created_at")
    )


# --------------------------------------------------
# EXPENSE DETAILS
# --------------------------------------------------

def get_expense_details(expense_id: int) -> dict:
    expense = (
        ExpenseItem.objects
        .select_related("supplier", "related_product")
        .get(id=expense_id)
    )

    payments = list(
        ExpensePayment.objects
        .filter(expense=expense)
        .select_related("expense", "expense__supplier")
        .order_by("paid_at")
    )

    total_paid = (
        ExpensePayment.objects
        .filter(expense=expense)
        .aggregate(total=Sum("amount"))
        .get("total")
        or Decimal("0.00")
    )

    remaining_balance = expense.total_price - total_paid

    return {
        "expense": expense,
        "payments": payments,
        "remaining_balance": remaining_balance,
    }
