# sync/handlers.py

from typing import Dict, Any, Tuple
from datetime import date, datetime, timezone
from django.core.exceptions import ValidationError

from employees.models import Employee
from POS.models import Receipt, POSSession, MenuItem, OrderItem, Payment, Order, CreditAccount, CashMovement
from POS.services import (
    open_pos_session as svc_open_pos_session,
    close_pos_session as svc_close_pos_session,
    create_receipt as svc_create_receipt,
    create_order as svc_create_order,
    add_order_item as svc_add_order_item,
    add_menu_order_item as svc_add_menu_order_item,
    submit_order as svc_submit_order,
    submit_pos_order as svc_submit_pos_order,
    recall_order as svc_recall_order,
    accept_payment as svc_accept_payment,
    create_credit_account as svc_create_credit_account,
    settle_credit as svc_settle_credit,
    record_cash_movement as svc_record_cash_movement,
    create_menu_item as svc_create_menu_item,
    update_menu_item as svc_update_menu_item,
    delete_menu_item as svc_delete_menu_item,
    set_menu_item_ingredients as svc_set_menu_item_ingredients,
)
from expenses.services import (
    create_expense_item as svc_create_expense_item,
    record_payment as svc_record_payment,
)
from inventory.models import Product, StockMovementReason
from inventory.services import (
    add_stock as svc_add_stock,
    remove_stock as svc_remove_stock,
    update_product_cost as svc_update_product_cost,
    submit_reconciliation as svc_submit_reconciliation,
)
from hr.services import self_check_in, self_check_out, request_leave, add_salary_payment as svc_add_salary_payment
from hr.models import AttendanceRecord, LeaveRequest, SalaryRecord, SalaryPayment


def _resolve(model, value):
    """Resolve either a server primary key or an offline client UUID."""
    if value in (None, ""):
        return None
    try:
        return model.objects.get(pk=int(value))
    except (ValueError, TypeError, model.DoesNotExist):
        if any(field.name == "client_id" for field in model._meta.fields):
            return model.objects.filter(client_id=str(value)).first()
        return None


def handle_create_receipt(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    session_id = payload.get("session_id") or payload.get("sessionId")
    if not session_id:
        raise ValidationError("session_id is required in payload")

    session = _resolve(POSSession, session_id)
    if not session or not session.is_active:
        raise ValidationError(f"Active session with ID {session_id} not found")

    receipt, created = svc_create_receipt(
        session=session,
        created_by=user,
        discount=payload.get("discount", 0),
        table_note=payload.get("table_note", ""),
        client_id=client_id,
    )

    return created, {
        "receipt_id": receipt.id,
        "receipt_number": receipt.receipt_number,
        "status": receipt.status,
    }


def handle_create_order(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    receipt_id = payload.get("receipt_id") or payload.get("receiptId")
    if not receipt_id:
        raise ValidationError("receipt_id is required in payload")

    try:
        receipt = _resolve(Receipt, receipt_id)
        if receipt is None:
            raise Receipt.DoesNotExist
    except Receipt.DoesNotExist:
        raise ValidationError(f"Receipt with ID {receipt_id} not found")

    order, created = svc_create_order(
        receipt=receipt,
        created_by=user,
        client_id=client_id,
    )

    return created, {
        "order_id": order.id,
        "receipt_id": order.receipt_id,
    }


def handle_add_order_item(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    from POS.models import Order

    existing = OrderItem.objects.filter(client_id=client_id).first()
    if existing:
        return False, {
            "order_item_id": existing.id,
            "order_id": existing.order_id,
            "line_total": str(existing.line_total),
        }

    order_id = payload.get("order_id") or payload.get("orderId")
    product_id = payload.get("product_id")
    if not order_id or not product_id:
        raise ValidationError("order_id and product_id are required in payload")

    try:
        order = _resolve(Order, order_id)
        if order is None:
            raise Order.DoesNotExist
    except Order.DoesNotExist:
        raise ValidationError(f"Order with ID {order_id} not found")

    try:
        product = _resolve(Product, product_id)
        if product is None:
            raise Product.DoesNotExist
    except Product.DoesNotExist:
        raise ValidationError(f"Product with ID {product_id} not found")

    item = svc_add_order_item(
        order=order,
        product=product,
        quantity=payload.get("quantity", 1),
        final_price=payload.get("final_price", payload.get("finalPrice", 0)),
        sold_by=user,
        price_override_reason=payload.get("price_override_reason"),
        client_id=client_id,
    )

    return True, {
        "order_item_id": item.id,
        "order_id": item.order_id,
        "line_total": str(item.line_total),
    }


def handle_add_menu_order_item(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    from POS.models import Order

    existing = OrderItem.objects.filter(client_id=client_id).first()
    if existing:
        return False, {
            "order_item_id": existing.id,
            "order_id": existing.order_id,
            "line_total": str(existing.line_total),
        }

    order_id = payload.get("order_id") or payload.get("orderId")
    menu_item_id = payload.get("menu_item_id")
    if not order_id or not menu_item_id:
        raise ValidationError("order_id and menu_item_id are required in payload")

    try:
        order = _resolve(Order, order_id)
        if order is None:
            raise Order.DoesNotExist
    except Order.DoesNotExist:
        raise ValidationError(f"Order with ID {order_id} not found")

    menu_item = _resolve(MenuItem, menu_item_id)
    if menu_item is None:
        raise ValidationError(f"MenuItem with ID {menu_item_id} not found")

    item = svc_add_menu_order_item(
        order=order,
        menu_item=menu_item,
        quantity=payload.get("quantity", 1),
        sold_by=user,
        client_id=client_id,
    )

    return True, {
        "order_item_id": item.id,
        "order_id": item.order_id,
        "line_total": str(item.line_total),
    }


def handle_submit_order(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    receipt_id = payload.get("receipt_id") or payload.get("receiptId")
    if not receipt_id:
        raise ValidationError("receipt_id is required in payload")

    try:
        receipt = _resolve(Receipt, receipt_id)
        if receipt is None:
            raise Receipt.DoesNotExist
    except Receipt.DoesNotExist:
        raise ValidationError(f"Receipt with ID {receipt_id} not found")

    if receipt.status != Receipt.DRAFT:
        return False, {"receipt_id": receipt.id, "status": receipt.status}

    updated_receipt = svc_submit_order(
        receipt=receipt,
        performed_by=user,
        emit_stock=payload.get("emit_stock", True),
    )

    return True, {
        "receipt_id": updated_receipt.id,
        "status": updated_receipt.status,
        "total": str(updated_receipt.total),
    }

def handle_submit_pos_order(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    """
    Atomic offline POS submission: receipt + order + items + submit in one
    transaction. The sync item's client_id is used as the receipt client_id
    so retries are idempotent.
    """
    raw_items = payload.get("items") or []
    if not raw_items:
        raise ValidationError("items is required in payload")

    session = None
    receipt = None
    receipt_ref = payload.get("receipt_id") or payload.get("receiptId")
    if receipt_ref:
        receipt = _resolve(Receipt, receipt_ref)
        if not receipt:
            raise ValidationError(f"Receipt {receipt_ref} not found")
    else:
        session_ref = payload.get("session_id") or payload.get("sessionId")
        if not session_ref:
            raise ValidationError("session_id is required in payload")
        session = _resolve(POSSession, session_ref)
        if not session or not session.is_active:
            raise ValidationError(f"Active session with ID {session_ref} not found")

    already_exists = Receipt.objects.filter(client_id=client_id).exists()

    items = []
    for entry in raw_items:
        items.append({
            "product_id": entry.get("product_id") or entry.get("productId"),
            "menu_item_id": entry.get("menu_item_id") or entry.get("menuItemId"),
            "quantity": entry.get("quantity", 1),
            "final_price": entry.get("final_price", entry.get("finalPrice")),
            "price_override_reason": (
                entry.get("price_override_reason")
                or entry.get("priceOverrideReason")
            ),
            "client_id": entry.get("client_id") or entry.get("clientId"),
        })

    result = svc_submit_pos_order(
        session=session,
        receipt=receipt,
        created_by=user,
        items=items,
        discount=payload.get("discount", 0),
        table_note=payload.get("table_note") or payload.get("tableNote") or "",
        client_id=client_id,
        order_client_id=(
            payload.get("order_client_id") or payload.get("orderClientId")
        ),
    )

    return not already_exists, {
        "receipt_id": result.id,
        "receipt_number": result.receipt_number,
        "status": result.status,
        "subtotal": str(result.subtotal),
        "total": str(result.total),
        "cogs": str(result.cogs),
        "submitted_at": (
            result.submitted_at.isoformat() if result.submitted_at else None
        ),
    }


def handle_accept_payment(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    existing = Payment.objects.filter(client_id=client_id).first()
    if existing:
        return False, {
            "payment_id": existing.id,
            "receipt_id": existing.receipt_id,
            "amount": str(existing.amount),
        }

    receipt_id = payload.get("receipt_id") or payload.get("receiptId")
    amount = payload.get("amount")
    method = payload.get("method")
    if not receipt_id or amount is None or not method:
        raise ValidationError("receipt_id, amount, and method are required in payload")

    receipt = _resolve(Receipt, receipt_id)
    if not receipt:
        raise ValidationError(f"Receipt {receipt_id} not found")
    payment = svc_accept_payment(
        receipt_id=receipt.id,
        amount=amount,
        method=method,
        received_by=user,
        client_id=client_id,
    )

    return True, {
        "payment_id": payment.id,
        "receipt_id": payment.receipt_id,
        "amount": str(payment.amount),
    }


def handle_create_expense(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    item_name = payload.get("item_name")
    unit_price = payload.get("unit_price")
    quantity = payload.get("quantity")
    if not item_name or unit_price is None or quantity is None:
        raise ValidationError("item_name, unit_price, and quantity are required in payload")

    amount_paid = payload.get("amount_paid")
    if amount_paid is not None and float(amount_paid) > 0:
        from employees.models import RolePermission
        is_admin = user.roles.filter(name__iexact="Admin").exists()
        can_pay = RolePermission.objects.filter(
            role__in=user.roles.all(), permission__code="expenses.pay"
        ).exists()
        if not (is_admin or can_pay):
            raise ValidationError("Permission denied: expenses.pay")

    initial_session_ref = (
        payload.get("initial_payment_pos_session_id")
        or payload.get("initialPaymentPosSessionId")
        or payload.get("pos_session_id")
        or payload.get("posSessionId")
    )
    initial_pos_session = None
    if initial_session_ref:
        initial_pos_session = _resolve(POSSession, initial_session_ref)
        if not initial_pos_session:
            raise ValidationError(f"POS session {initial_session_ref} not found")

    result = svc_create_expense_item(
        supplier_id=payload.get("supplier_id"),
        supplier_name=payload.get("supplier_name"),
        product_id=payload.get("product_id"),
        item_name=item_name,
        unit_price=unit_price,
        quantity=quantity,
        client_id=client_id,
        inventory_action=payload.get("inventory_action"),
        inventory_product_id=payload.get("inventory_product_id"),
        product_name=payload.get("product_name"),
        product_unit=payload.get("product_unit"),
        category_id=payload.get("category_id"),
        auto_deduct_on_sale=payload.get("auto_deduct_on_sale", False),
        product_client_id=payload.get("product_client_id"),
        initial_payment=payload.get("amount_paid"),
        initial_payment_method=payload.get("initial_payment_method") or payload.get("payment_method"),
        initial_payment_reference=payload.get("initial_payment_reference") or payload.get("payment_reference"),
        initial_payment_pos_session=initial_pos_session,
        performed_by=user,
        packaging=payload.get("packaging"),
        expense_date=(
            payload.get("expense_date")
            or payload.get("expenseDate")
        ),
    )

    expense = result["expense"]
    created = result["created"]

    return created, {
        "expense_id": expense.id,
        "item_name": expense.item_name,
        "total_price": str(expense.total_price),
        "product_id": expense.product_id,
    }
    

def handle_pay_balance(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    expense_id = payload.get("expense_id") or payload.get("expenseId")
    amount = payload.get("amount")
    if not expense_id or amount is None:
        raise ValidationError("expense_id and amount are required in payload")

    from expenses.models import ExpenseItem
    expense = _resolve(ExpenseItem, expense_id)
    if not expense:
        raise ValidationError(f"Expense {expense_id} not found")

    session_ref = payload.get("pos_session_id") or payload.get("posSessionId")
    pos_session = _resolve(POSSession, session_ref) if session_ref else None
    if session_ref and not pos_session:
        raise ValidationError(f"POS session {session_ref} not found")

    occurred_raw = payload.get("paid_at") or payload.get("paidAt")
    paid_at = None
    if isinstance(occurred_raw, str) and occurred_raw:
        paid_at = datetime.fromisoformat(occurred_raw.replace("Z", "+00:00"))
    elif isinstance(occurred_raw, (int, float)) and occurred_raw:
        ts_seconds = occurred_raw / 1000.0 if occurred_raw > 1e11 else occurred_raw
        paid_at = datetime.fromtimestamp(ts_seconds, tz=timezone.utc)

    result = svc_record_payment(
        expense_id=expense.id,
        amount=amount,
        client_id=client_id,
        paid_by=user,
        method=payload.get("method"),
        reference=payload.get("reference"),
        pos_session=pos_session,
        paid_at=paid_at,
    )
    payment = result["payment"]
    return result["created"], {
        "payment_id": payment.id,
        "expense_id": expense.id,
        "amount": str(payment.amount),
        "amount_paid": str(result["amount_paid"]),
        "balance": str(result["balance"]),
        "is_fully_paid": result["is_fully_paid"],
    }


def handle_add_stock(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    product_id = payload.get("product_id")
    quantity = payload.get("quantity")
    reason = payload.get("reason")
    if not product_id or quantity is None or not reason:
        raise ValidationError("product_id, quantity, and reason are required in payload")

    try:
        product = _resolve(Product, product_id)
        if product is None:
            raise Product.DoesNotExist
    except Product.DoesNotExist:
        raise ValidationError(f"Product with ID {product_id} not found")

    occurred_raw = payload.get("occurred_at") or payload.get("occurredAt")
    occurred_at = None
    if isinstance(occurred_raw, str) and occurred_raw:
        occurred_at = datetime.fromisoformat(occurred_raw.replace("Z", "+00:00"))
    elif isinstance(occurred_raw, (int, float)) and occurred_raw:
        ts_seconds = occurred_raw / 1000.0 if occurred_raw > 1e11 else occurred_raw
        occurred_at = datetime.fromtimestamp(ts_seconds, tz=timezone.utc)

    balance_return_for = None
    br_ref = (
        payload.get("balance_return_for_reason_id")
        or payload.get("balanceReturnForReasonId")
    )
    if br_ref:
        balance_return_for = _resolve(StockMovementReason, br_ref)
        if balance_return_for is None:
            raise ValidationError(f"Reason {br_ref} not found")

    movement, created = svc_add_stock(
        product=product,
        quantity=float(quantity),
        reason=reason,
        performed_by=user,
        expense_item_id=payload.get("expense_item_id"),
        funded_by_business=payload.get("funded_by_business", True),
        group_id=payload.get("group_id"),
        notes=payload.get("notes"),
        client_id=client_id,
        packaging=payload.get("packaging"),
        balance_return_for=balance_return_for,
        occurred_at=occurred_at,
    )

    return created, {
        "movement_id": movement.id,
        "movement_type": movement.movement_type,
        "quantity": float(movement.quantity),
    }


def handle_submit_stock_count(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    raw_counts = payload.get("counts")
    if not raw_counts:
        raise ValidationError("counts is required in payload")

    counts = []
    for entry in raw_counts:
        product_ref = (
            entry.get("product_id")
            or entry.get("productId")
            or entry.get("product_client_id")
            or entry.get("productClientId")
        )
        if not product_ref:
            raise ValidationError("product_id is required for each count")
        product = _resolve(Product, product_ref)
        if product is None:
            raise ValidationError(f"Product {product_ref} not found")
        if entry.get("counted_quantity") is None:
            raise ValidationError("counted_quantity is required for each count")
        counts.append({
            "product_id": product.id,
            "counted_quantity": entry.get("counted_quantity"),
            "client_id": entry.get("client_id") or entry.get("clientId"),
        })

    occurred_raw = payload.get("occurred_at") or payload.get("occurredAt")
    reconciliations, created = svc_submit_reconciliation(
        counts=counts,
        counted_by=user,
        occurred_at=occurred_raw,
    )

    return created, {
        "reconciliations": [
            {
                "reconciliation_id": r.id,
                "product_id": r.product_id,
                "counted_quantity": r.counted_quantity,
                "system_quantity": r.system_quantity,
                "difference": r.difference,
                "status": r.status,
                "client_id": str(r.client_id) if r.client_id else None,
            }
            for r in reconciliations
        ],
    }


def handle_remove_stock(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    product_id = payload.get("product_id")
    quantity = payload.get("quantity")
    reason = payload.get("reason")
    if not product_id or quantity is None or not reason:
        raise ValidationError("product_id, quantity, and reason are required in payload")

    try:
        product = _resolve(Product, product_id)
        if product is None:
            raise Product.DoesNotExist
    except Product.DoesNotExist:
        raise ValidationError(f"Product with ID {product_id} not found")

    occurred_raw = payload.get("occurred_at") or payload.get("occurredAt")
    occurred_at = None
    if isinstance(occurred_raw, str) and occurred_raw:
        occurred_at = datetime.fromisoformat(occurred_raw.replace("Z", "+00:00"))
    elif isinstance(occurred_raw, (int, float)) and occurred_raw:
        ts_seconds = occurred_raw / 1000.0 if occurred_raw > 1e11 else occurred_raw
        occurred_at = datetime.fromtimestamp(ts_seconds, tz=timezone.utc)

    movement, created = svc_remove_stock(
        product=product,
        quantity=float(quantity),
        reason=reason,
        performed_by=user,
        group_id=payload.get("group_id"),
        notes=payload.get("notes"),
        client_id=client_id,
        packaging=payload.get("packaging"),
        occurred_at=occurred_at,
    )

    return created, {
        "movement_id": movement.id,
        "movement_type": movement.movement_type,
        "quantity": float(movement.quantity),
    }


def handle_create_category(user, payload, client_id):
    from inventory.models import Category
    category = Category.objects.filter(client_id=client_id).first()
    created = category is None
    if category is None:
        category, _ = Category.objects.get_or_create(
            name__iexact=(payload.get("name") or "").strip(),
            defaults={"name": (payload.get("name") or "").strip(), "client_id": client_id},
        )
        if category.client_id is None:
            category.client_id = client_id
            category.save(update_fields=["client_id"])
    return created, {"category_id": category.id}


def handle_create_product(user, payload, client_id):
    from inventory.models import Category
    category = _resolve(Category, payload.get("category_id"))
    name = (payload.get("name") or "").strip()
    product = Product.objects.filter(client_id=client_id).first()
    if product:
        created = False
    else:
        product = Product.objects.filter(name__iexact=name).first()
        created = product is None
        if product is None:
            product = Product.objects.create(
                name=name, unit=payload.get("unit") or "pcs", category=category,
                auto_deduct_on_sale=payload.get("auto_deduct_on_sale", False),
                client_id=client_id,
            )
        elif product.client_id is None:
            product.client_id = client_id
            product.save(update_fields=["client_id"])

    cost = payload.get("cost_per_unit")
    if cost is None:
        cost = payload.get("costPerUnit")
    if cost is not None and (created or product.cost_per_unit is None):
        svc_update_product_cost(
            product=product,
            cost_per_unit=cost,
            cost_packaging=payload.get("cost_packaging") or payload.get("costPackaging"),
        )

    if created and float(payload.get("quantity") or 0) > 0:
        reason = payload.get("reason") or "ADJUSTMENT"
        if reason == "PURCHASE":
            reason = "ADJUSTMENT"
        svc_add_stock(
            product=product,
            quantity=float(payload["quantity"]),
            reason=reason,
            performed_by=user,
            funded_by_business=False,
            notes=payload.get("notes"),
        )
    return created, {"product_id": product.id}


def handle_create_product_with_stock(user, payload, client_id):
    from expenses.models import ExpenseItem
    from inventory.models import Category
    category = _resolve(Category, payload.get("category_id"))
    expense = _resolve(ExpenseItem, payload.get("expense_item_id"))
    if not expense:
        raise ValidationError("Expense item not found for initial stock")
    product, _ = Product.objects.get_or_create(
        name__iexact=(payload.get("name") or "").strip(),
        defaults={
            "name": (payload.get("name") or "").strip(),
            "unit": payload.get("unit") or "pcs",
            "category": category,
            "auto_deduct_on_sale": payload.get("auto_deduct_on_sale", False),
            "client_id": client_id,
        },
    )
    if product.client_id is None:
        product.client_id = client_id
        product.save(update_fields=["client_id"])
    if product.movements.filter(expense_item=expense, reason_code="PURCHASE").exists():
        return False, {"product_id": product.id}
    from inventory.models import StockMovement
    from inventory.services import to_base_units, get_system_reason, apply_purchase_cost
    from decimal import Decimal

    # Get PURCHASE reason
    purchase_reason = get_system_reason("PURCHASE")

    base_quantity = to_base_units(product, payload.get("quantity"), payload.get("packaging"))
    apply_purchase_cost(
        product=product,
        base_quantity=base_quantity,
        total_cost=expense.unit_price * Decimal(str(payload.get("quantity") or 0)),
    )

    StockMovement.objects.create(
        product=product,
        quantity=base_quantity,
        movement_type="IN",
        reason=purchase_reason,
        reason_code=purchase_reason.code,
        expense_item=expense, funded_by_business=True,
        performed_by=user,
    )
    return True, {"product_id": product.id}


def handle_update_product_cost(user, payload, client_id):
    product = _resolve(Product, payload.get("product_id") or payload.get("productId"))
    if not product:
        raise ValidationError("Product not found")

    cost = payload.get("cost_per_unit")
    if cost is None:
        cost = payload.get("costPerUnit")
    if cost is None:
        raise ValidationError("cost_per_unit is required in payload")

    packaging = payload.get("cost_packaging") or payload.get("costPackaging")
    product = svc_update_product_cost(
        product=product,
        cost_per_unit=cost,
        cost_packaging=packaging,
    )
    return True, {
        "product_id": product.id,
        "cost_per_unit": str(product.cost_per_unit),
    }


def _resolve_menu_item(payload):
    ref = (
        payload.get("menu_item_id")
        or payload.get("menuItemId")
        or payload.get("item_id")
        or payload.get("itemId")
        or payload.get("menu_item_client_id")
        or payload.get("menuItemClientId")
    )
    return _resolve(MenuItem, ref), ref


def _optional_bool(payload, *keys):
    for key in keys:
        if key in payload and payload.get(key) is not None:
            return bool(payload.get(key))
    return None


def _menu_item_response(item):
    return {
        "menu_item_id": item.id,
        "client_id": str(item.client_id) if item.client_id else None,
        "name": item.name,
        "price": str(item.price),
        "category": item.category,
        "is_available": item.is_available,
        "is_pinned": item.is_pinned,
        "product_id": item.product_id,
        "stock_reason_id": item.stock_reason_id,
    }


def handle_create_menu_item(user, payload, client_id):
    existing = MenuItem.objects.filter(client_id=client_id).first()
    if existing:
        return False, _menu_item_response(existing)

    if payload.get("price") is None:
        raise ValidationError("price is required in payload")

    product_ref = (
        payload.get("product_id")
        or payload.get("productId")
        or payload.get("product_client_id")
        or payload.get("productClientId")
    )
    product = _resolve(Product, product_ref) if product_ref else None
    if product_ref and not product:
        raise ValidationError("Product not found")

    stock_reason_id = payload.get("stock_reason_id") or payload.get("stockReasonId")
    is_pinned = _optional_bool(payload, "is_pinned", "isPinned")
    is_available = _optional_bool(payload, "is_available", "isAvailable")
    item = svc_create_menu_item(
        name=payload.get("name") or "",
        emoji=payload.get("emoji") or "🛒",
        price=payload.get("price"),
        category=payload.get("category") or MenuItem.OTHER,
        is_pinned=is_pinned if is_pinned is not None else False,
        is_available=is_available if is_available is not None else True,
        client_id=client_id,
        product_id=product.id if product else None,
        stock_reason_id=int(stock_reason_id) if stock_reason_id else None,
    )
    return True, _menu_item_response(item)


def handle_update_menu_item(user, payload, client_id):
    item, _ = _resolve_menu_item(payload)
    if not item:
        raise ValidationError("Menu item not found")

    stock_reason_id = payload.get("stock_reason_id") or payload.get("stockReasonId")
    updated = svc_update_menu_item(
        item_id=item.id,
        name=payload.get("name"),
        emoji=payload.get("emoji"),
        price=payload.get("price"),
        category=payload.get("category"),
        is_pinned=_optional_bool(payload, "is_pinned", "isPinned"),
        is_available=_optional_bool(payload, "is_available", "isAvailable"),
        stock_reason_id=int(stock_reason_id) if stock_reason_id else None,
        clear_stock_reason=bool(
            payload.get("clear_stock_reason", payload.get("clearStockReason", False))
        ),
    )
    return True, _menu_item_response(updated)


def handle_delete_menu_item(user, payload, client_id):
    item, ref = _resolve_menu_item(payload)
    if not item:
        return False, {"menu_item_id": ref, "deleted": True}
    svc_delete_menu_item(item_id=item.id)
    return True, {"menu_item_id": item.id, "deleted": True}


def handle_set_menu_item_ingredients(user, payload, client_id):
    item, _ = _resolve_menu_item(payload)
    if not item:
        raise ValidationError("Menu item not found")
    if "ingredients" not in payload or payload.get("ingredients") is None:
        raise ValidationError("ingredients is required in payload")

    raw_ingredients = payload.get("ingredients")
    if not isinstance(raw_ingredients, list):
        raise ValidationError("ingredients must be a list")

    rows = []
    for entry in raw_ingredients:
        if not isinstance(entry, dict):
            raise ValidationError("Each ingredient must be an object")
        product_ref = (
            entry.get("product_id")
            or entry.get("productId")
            or entry.get("product_client_id")
            or entry.get("productClientId")
        )
        product = _resolve(Product, product_ref) if product_ref else None
        if not product:
            raise ValidationError("Ingredient product not found")
        if entry.get("quantity") is None:
            raise ValidationError("Ingredient quantity is required")
        rows.append({
            "product_id": product.id,
            "quantity": entry.get("quantity"),
            "client_id": entry.get("client_id") or entry.get("clientId"),
        })

    saved = svc_set_menu_item_ingredients(menu_item=item, ingredients=rows)
    return True, {
        "menu_item_id": item.id,
        "ingredients": [
            {
                "product_id": ing.product_id,
                "quantity": float(ing.quantity),
                "client_id": str(ing.client_id) if ing.client_id else None,
            }
            for ing in saved
        ],
    }


def handle_add_stock_from_expense(user, payload, client_id):
    from expenses.models import ExpenseItem
    from inventory.models import StockMovement
    prior = StockMovement.objects.filter(client_id=client_id).first()
    if prior:
        return False, {"movement_id": prior.id}
    product = _resolve(Product, payload.get("product_id"))
    expense = _resolve(ExpenseItem, payload.get("expense_item_id"))
    if not product or not expense:
        raise ValidationError("Product and expense must exist before adding stock")
    movement, created = svc_add_stock(
        product=product, quantity=float(payload.get("quantity") or 0),
        reason="PURCHASE", performed_by=user, expense_item_id=expense.id,
        funded_by_business=True, client_id=client_id,
        packaging=payload.get("packaging"),
    )
    return created, {"movement_id": movement.id}


def handle_refund_receipt(user, payload, client_id):
    from POS.services import refund_receipt as svc_refund
    receipt = _resolve(Receipt, payload.get("receipt_id") or payload.get("receiptId"))
    if not receipt:
        raise ValidationError("Receipt not found")
    if receipt.status == Receipt.REFUNDED:
        return False, {"receipt_id": receipt.id, "status": receipt.status}
    session_ref = payload.get("pos_session_id") or payload.get("posSessionId")
    pos_session = _resolve(POSSession, session_ref) if session_ref else None
    updated = svc_refund(
        receipt_id=receipt.id,
        reason=payload.get("reason") or "",
        refunded_by=user,
        restock_inventory=bool(payload.get("restock_inventory", False)),
        refund_method=payload.get("refund_method") or payload.get("refundMethod"),
        pos_session=pos_session,
        cash_out_client_id=payload.get("cash_out_client_id"),
    )
    return True, {"receipt_id": updated.id, "status": updated.status}


def handle_self_check_in(user, payload, client_id):
    record = self_check_in(employee=user, client_id=client_id)
    return True, {"attendance_id": record.id, "date": record.date.isoformat()}


def handle_self_check_out(user, payload, client_id):
    prior = AttendanceRecord.objects.filter(checkout_client_id=client_id).first()
    if prior:
        return False, {"attendance_id": prior.id}
    record = self_check_out(employee=user, client_id=client_id)
    return True, {"attendance_id": record.id}


def handle_request_leave(user, payload, client_id):
    start_date = payload.get("start_date") or payload.get("startDate")
    end_date = payload.get("end_date") or payload.get("endDate")
    leave = request_leave(
        employee=user,
        leave_type=payload.get("leave_type") or payload.get("leaveType"),
        start_date=date.fromisoformat(start_date) if isinstance(start_date, str) else start_date,
        end_date=date.fromisoformat(end_date) if isinstance(end_date, str) else end_date,
        reason=payload.get("reason"),
        client_id=client_id,
    )
    return True, {"leave_request_id": leave.id, "status": leave.status}


def handle_open_pos_session(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    opening_cash = payload.get("opening_cash", payload.get("openingCash", 0))
    session, created = svc_open_pos_session(
        employee=user,
        opening_cash=opening_cash,
        client_id=client_id,
        return_created=True,
    )
    return created, {
        "session_id": session.id,
        "opening_cash": str(session.opening_cash),
        "is_active": session.is_active,
    }


def handle_close_pos_session(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    session_ref = payload.get("session_id") or payload.get("sessionId")
    if not session_ref:
        raise ValidationError("session_id is required in payload")
    closing_cash = payload.get("closing_cash", payload.get("closingCash"))
    if closing_cash is None:
        raise ValidationError("closing_cash is required in payload")

    session = _resolve(POSSession, session_ref)
    if not session:
        raise ValidationError(f"POS session {session_ref} not found")

    updated, created = svc_close_pos_session(
        session=session,
        closing_cash=closing_cash,
        return_created=True,
    )
    return created, {
        "session_id": updated.id,
        "closing_cash": str(updated.closing_cash),
        "is_active": updated.is_active,
    }


def handle_create_credit(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    receipt_ref = payload.get("receipt_id") or payload.get("receiptId")
    customer_name = payload.get("customer_name") or payload.get("customerName")
    due_date_raw = payload.get("due_date") or payload.get("dueDate")
    if not receipt_ref or not customer_name or not due_date_raw:
        raise ValidationError("receipt_id, customer_name, and due_date are required in payload")

    receipt = _resolve(Receipt, receipt_ref)
    if not receipt:
        raise ValidationError(f"Receipt {receipt_ref} not found")

    existing_credit = CreditAccount.objects.filter(receipt=receipt).first()
    if existing_credit:
        return False, {
            "credit_id": existing_credit.id,
            "receipt_id": existing_credit.receipt_id,
            "credit_amount": str(existing_credit.credit_amount),
            "is_settled": existing_credit.is_settled,
        }

    due_date = date.fromisoformat(due_date_raw) if isinstance(due_date_raw, str) else due_date_raw
    credit, created = svc_create_credit_account(
        receipt=receipt,
        customer_name=customer_name,
        customer_phone=payload.get("customer_phone") or payload.get("customerPhone"),
        due_date=due_date,
        approved_by=user,
        client_id=client_id,
        return_created=True,
    )
    return created, {
        "credit_id": credit.id,
        "receipt_id": credit.receipt_id,
        "credit_amount": str(credit.credit_amount),
        "is_settled": credit.is_settled,
    }


def handle_settle_credit(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    credit_ref = payload.get("credit_id") or payload.get("creditId")
    amount = payload.get("amount")
    method = payload.get("method")
    if not credit_ref or amount is None or not method:
        raise ValidationError("credit_id, amount, and method are required in payload")

    credit = _resolve(CreditAccount, credit_ref)
    if not credit:
        raise ValidationError(f"Credit account {credit_ref} not found")

    payment, created = svc_settle_credit(
        credit_id=credit.id,
        amount=amount,
        method=method,
        settled_by=user,
        client_id=client_id,
        return_created=True,
    )
    credit.refresh_from_db(fields=["is_settled"])
    return created, {
        "payment_id": payment.id,
        "credit_id": credit.id,
        "receipt_id": payment.receipt_id,
        "amount": str(payment.amount),
        "is_settled": credit.is_settled,
    }


def handle_recall_order(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    receipt_ref = payload.get("receipt_id") or payload.get("receiptId")
    if not receipt_ref:
        raise ValidationError("receipt_id is required in payload")

    receipt = _resolve(Receipt, receipt_ref)
    if not receipt:
        raise ValidationError(f"Receipt {receipt_ref} not found")

    if receipt.status == Receipt.DRAFT:
        return False, {"receipt_id": receipt.id, "status": receipt.status}

    updated = svc_recall_order(receipt=receipt, recalled_by=user)
    return True, {"receipt_id": updated.id, "status": updated.status}


def handle_record_salary_payment(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    record_ref = payload.get("salary_record_id") or payload.get("salaryRecordId")
    amount = payload.get("amount")
    method = (
        payload.get("payment_method")
        or payload.get("paymentMethod")
        or payload.get("method")
    )
    if not record_ref or amount is None or not method:
        raise ValidationError(
            "salary_record_id, amount, and payment_method are required in payload"
        )

    existing = SalaryPayment.objects.filter(client_id=client_id).first()
    if existing:
        return False, {
            "salary_payment_id": existing.id,
            "salary_record_id": existing.salary_record_id,
            "amount": str(existing.amount),
        }

    record = _resolve(SalaryRecord, record_ref)
    if not record:
        raise ValidationError(f"Salary record {record_ref} not found")

    payment = svc_add_salary_payment(
        salary_record=record,
        amount=amount,
        payment_method=method,
        paid_by=user,
        reference=payload.get("reference"),
        notes=payload.get("notes"),
        client_id=client_id,
    )
    record.refresh_from_db(fields=["status", "total_paid", "balance"])
    return True, {
        "salary_payment_id": payment.id,
        "salary_record_id": record.id,
        "amount": str(payment.amount),
        "payment_method": payment.payment_method,
        "salary_status": record.status,
        "total_paid": str(record.total_paid),
        "balance": str(record.balance),
    }


def handle_record_cash_movement(
    user: Employee, payload: Dict[str, Any], client_id: str
) -> Tuple[bool, Dict[str, Any]]:
    direction = payload.get("direction")
    category = payload.get("category")
    amount = payload.get("amount")
    if not direction or not category or amount is None:
        raise ValidationError("direction, category, and amount are required in payload")

    session_ref = payload.get("pos_session_id") or payload.get("posSessionId")
    pos_session = _resolve(POSSession, session_ref) if session_ref else None
    if session_ref and not pos_session:
        raise ValidationError(f"POS session {session_ref} not found")

    occurred_raw = payload.get("occurred_at") or payload.get("occurredAt")
    occurred_at = None
    if isinstance(occurred_raw, str) and occurred_raw:
        occurred_at = datetime.fromisoformat(occurred_raw.replace("Z", "+00:00"))
    elif isinstance(occurred_raw, (int, float)) and occurred_raw:
        ts_seconds = occurred_raw / 1000.0 if occurred_raw > 1e11 else occurred_raw
        occurred_at = datetime.fromtimestamp(ts_seconds, tz=timezone.utc)

    movement, created = svc_record_cash_movement(
        recorded_by=user,
        direction=direction,
        category=category,
        amount=amount,
        method=payload.get("method") or CashMovement.CASH,
        pos_session=pos_session,
        reference=payload.get("reference"),
        notes=payload.get("notes") or "",
        client_id=client_id,
        occurred_at=occurred_at,
    )
    return created, {
        "cash_movement_id": movement.id,
        "direction": movement.direction,
        "category": movement.category,
        "amount": str(movement.amount),
        "method": movement.method,
    }
