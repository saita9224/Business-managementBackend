# sync/pull.py

from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, Any, Optional

from django.db.models import Sum, Q, Value, DecimalField
from django.db.models.functions import Coalesce

from inventory.models import (
    Product,
    Category,
    StockMovement,
    StockMovementReason,
    StockReconciliation,
)
from POS.models import (
    Receipt,
    Order,
    OrderItem,
    Payment,
    MenuCategory,
    MenuItem,
    POSSession,
    CreditAccount,
    CashMovement,
)
from expenses.models import ExpenseItem, ExpensePayment
from hr.models import AttendanceRecord, LeaveRequest, SalaryRecord, SalaryPayment, EmployeeContract
from employees.models import Employee


def _parse_timestamp(last_pulled_at: Optional[float]) -> Optional[datetime]:
    if not last_pulled_at or last_pulled_at <= 0:
        return None

    # Handle milliseconds vs seconds
    ts_seconds = last_pulled_at / 1000.0 if last_pulled_at > 1e11 else last_pulled_at
    return datetime.fromtimestamp(ts_seconds, tz=timezone.utc)


def _to_epoch_ms(dt: Optional[datetime]) -> Optional[int]:
    if not dt:
        return None
    return int(dt.timestamp() * 1000)


def serialize_product(p: Product) -> Dict[str, Any]:
    # When the queryset annotates _stock_in/_stock_out (see
    # _with_stock below), use them — p.current_stock would run
    # two aggregate queries per product (N+1 on every pull).
    stock_in = getattr(p, "_stock_in", None)
    if stock_in is not None:
        current_stock = float(stock_in - (p._stock_out or 0))
    else:
        current_stock = float(p.current_stock)
    return {
        "id": str(p.id),
        "client_id": str(p.client_id) if p.client_id else None,
        "name": p.name,
        "category_id": str(p.category_id) if p.category_id else None,
        "unit": p.unit,
        "current_stock": current_stock,
        "auto_deduct_on_sale": p.auto_deduct_on_sale,
        "cost_per_unit": str(p.cost_per_unit) if p.cost_per_unit is not None else None,
        "cost_generated": p.cost_generated,
        "reorder_level": str(p.reorder_level) if p.reorder_level is not None else None,
        "created_at": _to_epoch_ms(p.created_at),
        "updated_at": _to_epoch_ms(p.updated_at),
    }


def serialize_category(c: Category) -> Dict[str, Any]:
    return {
        "id": str(c.id),
        "client_id": str(c.client_id) if c.client_id else None,
        "name": c.name,
        "updated_at": _to_epoch_ms(c.updated_at),
    }


def serialize_menu_category(mc: MenuCategory) -> Dict[str, Any]:
    return {
        "id": str(mc.id),
        "key": mc.key,
        "label": mc.label,
        "created_at": _to_epoch_ms(mc.created_at),
        "updated_at": _to_epoch_ms(mc.updated_at),
    }


def serialize_menu_item(mi: MenuItem) -> Dict[str, Any]:
    client_id = getattr(mi, "client_id", None)
    ingredients = getattr(mi, "ingredients", None)
    ingredient_rows = (
        ingredients.all()
        if ingredients is not None and hasattr(ingredients, "all")
        else []
    )
    return {
        "id": str(mi.id),
        "client_id": str(client_id) if client_id else None,
        "name": mi.name,
        "category": mi.category,
        "emoji": mi.emoji,
        "price": str(mi.price),
        "product_id": str(mi.product_id) if mi.product_id else None,
        "stock_reason_id": str(mi.stock_reason_id) if mi.stock_reason_id else None,
        "is_available": mi.is_available,
        "is_pinned": mi.is_pinned,
        "ingredients": [
            {
                "id": str(ing.id),
                "client_id": str(ing.client_id) if ing.client_id else None,
                "product_id": str(ing.product_id),
                "quantity": float(ing.quantity),
            }
            for ing in ingredient_rows
        ],
        "created_at": _to_epoch_ms(mi.created_at),
        "updated_at": _to_epoch_ms(mi.updated_at),
    }


def serialize_receipt(r: Receipt) -> Dict[str, Any]:
    return {
        "id": str(r.id),
        "client_id": str(r.client_id) if r.client_id else None,
        "receipt_number": r.receipt_number,
        "session_id": str(r.session_id),
        "status": r.status,
        "subtotal": str(r.subtotal),
        "total": str(r.total),
        "discount": str(r.discount),
        "cogs": str(r.cogs),
        "table_note": r.table_note,
        "refunded_at": _to_epoch_ms(r.refunded_at),
        "created_at": _to_epoch_ms(r.created_at),
        "updated_at": _to_epoch_ms(r.updated_at),
        "submitted_at": _to_epoch_ms(r.submitted_at),
    }


def serialize_order(o: Order) -> Dict[str, Any]:
    return {
        "id": str(o.id),
        "client_id": str(o.client_id) if o.client_id else None,
        "receipt_id": str(o.receipt_id),
        "created_by_id": str(o.created_by_id) if o.created_by_id else None,
        "created_at": _to_epoch_ms(o.created_at),
    }


def serialize_order_item(oi: OrderItem) -> Dict[str, Any]:
    return {
        "id": str(oi.id),
        "client_id": str(oi.client_id) if oi.client_id else None,
        "order_id": str(oi.order_id),
        "product_id": str(oi.product_id),
        "product_name": oi.product_name,
        "quantity": float(oi.quantity),
        "listed_price": str(oi.listed_price),
        "final_price": str(oi.final_price),
        "line_total": str(oi.line_total),
        "menu_item_id": str(oi.menu_item_id) if oi.menu_item_id else None,
        "created_at": _to_epoch_ms(oi.created_at),
    }


def serialize_payment(p: Payment) -> Dict[str, Any]:
    return {
        "id": str(p.id),
        "client_id": str(p.client_id) if p.client_id else None,
        "receipt_id": str(p.receipt_id),
        "amount": str(p.amount),
        "method": p.method,
        "created_at": _to_epoch_ms(p.created_at),
    }


def serialize_expense(e: ExpenseItem) -> Dict[str, Any]:
    # e.payments.all() uses the prefetch cache when the queryset
    # prefetches payments (see _expenses_prefetch below); without
    # it this is one query per expense — same cost as the old
    # per-expense aggregate, never worse.
    paid = sum((p.amount for p in e.payments.all()), Decimal("0"))
    return {
        "id": str(e.id),
        "client_id": str(e.client_id) if e.client_id else None,
        "supplier_id": str(e.supplier_id) if e.supplier_id else None,
        "product_id": str(e.product_id) if e.product_id else None,
        "item_name": e.item_name,
        "quantity": float(e.quantity),
        "unit_price": str(e.unit_price),
        "total_price": str(e.total_price),
        "amount_paid": str(paid),
        "balance": str(e.total_price - paid),
        "is_fully_paid": paid >= e.total_price,
        "supplier_name": e.supplier.name if e.supplier else "",
        "expense_date": e.expense_date.isoformat(),
        "is_backdated": e.is_backdated,
        "created_at": _to_epoch_ms(e.created_at),
    }


def serialize_stock_movement_reason(r: StockMovementReason) -> Dict[str, Any]:
    return {
        "id": str(r.id),
        "code": r.code,
        "name": r.name,
        "applies_to_in": r.applies_to_in,
        "applies_to_out": r.applies_to_out,
        "requires_expense": r.requires_expense,
        "is_sale_related": r.is_sale_related,
        "requires_verification": r.requires_verification,
        "verification_permission": r.verification_permission,
        "category": r.category,
        "consumption_type": r.consumption_type,
        "sort_order": r.sort_order,
        "is_system": r.is_system,
        "is_active": r.is_active,
        "reason_products": [
            {
                "product_id": str(rp.product_id),
                "quantity": float(rp.quantity),
            }
            for rp in r.reason_products.all()
        ],
        "created_at": _to_epoch_ms(r.created_at),
        "updated_at": _to_epoch_ms(r.updated_at),
    }


def serialize_stock_movement(sm: StockMovement) -> Dict[str, Any]:
    return {
        "id": str(sm.id),
        "client_id": str(sm.client_id) if sm.client_id else None,
        "product_id": str(sm.product_id),
        "quantity": float(sm.quantity),
        "movement_type": sm.movement_type,
        "reason": sm.reason_code,
        "balance_return_for_reason_id": (
            str(sm.balance_return_for_id) if sm.balance_return_for_id else None
        ),
        "notes": sm.notes,
        "occurred_at": _to_epoch_ms(sm.occurred_at),
        "is_backdated": sm.is_backdated,
        "created_at": _to_epoch_ms(sm.created_at),
    }


def serialize_stock_reconciliation(sr: StockReconciliation) -> Dict[str, Any]:
    return {
        "id": str(sr.id),
        "client_id": str(sr.client_id) if sr.client_id else None,
        "product_id": str(sr.product_id),
        "system_quantity": sr.system_quantity,
        "counted_quantity": sr.counted_quantity,
        "difference": sr.difference,
        "status": sr.status,
        "counted_by_id": str(sr.counted_by_id) if sr.counted_by_id else None,
        "counted_at": _to_epoch_ms(sr.counted_at),
        "occurred_at": _to_epoch_ms(sr.occurred_at),
        "is_backdated": sr.is_backdated,
        "approved_by_id": str(sr.approved_by_id) if sr.approved_by_id else None,
        "approved_at": _to_epoch_ms(sr.approved_at),
        "notes": sr.notes,
        "updated_at": _to_epoch_ms(sr.updated_at),
    }


def serialize_expense_payment(ep: ExpensePayment) -> Dict[str, Any]:
    return {
        "id": str(ep.id),
        "client_id": str(ep.client_id) if ep.client_id else None,
        "expense_id": str(ep.expense_id),
        "amount": str(ep.amount),
        "method": ep.method,
        "reference": ep.reference,
        "paid_by_id": str(ep.paid_by_id) if ep.paid_by_id else None,
        "pos_session_id": str(ep.pos_session_id) if ep.pos_session_id else None,
        "paid_at": _to_epoch_ms(ep.paid_at),
        "is_backdated": ep.is_backdated,
    }


def serialize_pos_session(s: POSSession) -> Dict[str, Any]:
    return {
        "id": str(s.id),
        "client_id": str(s.client_id) if s.client_id else None,
        "employee_id": str(s.employee_id),
        "employee_name": s.employee.name if s.employee_id else None,
        "opening_cash": str(s.opening_cash),
        "closing_cash": str(s.closing_cash) if s.closing_cash is not None else None,
        "is_active": s.is_active,
        "opened_at": _to_epoch_ms(s.opened_at),
        "closed_at": _to_epoch_ms(s.closed_at),
    }


def serialize_credit_account(c: CreditAccount) -> Dict[str, Any]:
    return {
        "id": str(c.id),
        "client_id": str(c.client_id) if c.client_id else None,
        "receipt_id": str(c.receipt_id),
        "customer_name": c.customer_name,
        "customer_phone": c.customer_phone,
        "credit_amount": str(c.credit_amount),
        "due_date": c.due_date.isoformat() if c.due_date else None,
        "is_settled": c.is_settled,
        "settled_at": _to_epoch_ms(c.settled_at),
        "created_at": _to_epoch_ms(c.created_at),
        "updated_at": _to_epoch_ms(c.updated_at),
    }


def serialize_cash_movement(cm: CashMovement) -> Dict[str, Any]:
    return {
        "id": str(cm.id),
        "client_id": str(cm.client_id) if cm.client_id else None,
        "pos_session_id": str(cm.pos_session_id) if cm.pos_session_id else None,
        "recorded_by_id": str(cm.recorded_by_id) if cm.recorded_by_id else None,
        "direction": cm.direction,
        "category": cm.category,
        "amount": str(cm.amount),
        "method": cm.method,
        "reference": cm.reference,
        "notes": cm.notes,
        "receipt_id": str(cm.receipt_id) if cm.receipt_id else None,
        "expense_payment_id": str(cm.expense_payment_id) if cm.expense_payment_id else None,
        "salary_payment_id": str(cm.salary_payment_id) if cm.salary_payment_id else None,
        "occurred_at": _to_epoch_ms(cm.occurred_at),
        "is_backdated": cm.is_backdated,
        "created_at": _to_epoch_ms(cm.created_at),
    }


def serialize_attendance_record(ar: AttendanceRecord) -> Dict[str, Any]:
    return {
        "id": str(ar.id),
        "checkin_client_id": ar.checkin_client_id,
        "checkout_client_id": ar.checkout_client_id,
        "employee_id": str(ar.employee_id),
        "date": ar.date.isoformat(),
        "time_in": ar.time_in.isoformat() if ar.time_in else None,
        "time_out": ar.time_out.isoformat() if ar.time_out else None,
        "status": ar.status,
        "source": ar.source,
        "notes": ar.notes,
        "recorded_by_id": str(ar.recorded_by_id) if ar.recorded_by_id else None,
        "created_at": _to_epoch_ms(ar.created_at),
        "updated_at": _to_epoch_ms(ar.updated_at),
    }


def serialize_leave_request(lr: LeaveRequest) -> Dict[str, Any]:
    return {
        "id": str(lr.id),
        "client_id": lr.client_id,
        "employee_id": str(lr.employee_id),
        "leave_type": lr.leave_type,
        "start_date": lr.start_date.isoformat(),
        "end_date": lr.end_date.isoformat(),
        "reason": lr.reason,
        "status": lr.status,
        "reviewed_by_id": str(lr.reviewed_by_id) if lr.reviewed_by_id else None,
        "reviewed_at": _to_epoch_ms(lr.reviewed_at),
        "review_notes": lr.review_notes,
        "created_at": _to_epoch_ms(lr.created_at),
        "updated_at": _to_epoch_ms(lr.updated_at),
    }


def serialize_salary_record(sr: SalaryRecord) -> Dict[str, Any]:
    return {
        "id": str(sr.id),
        "employee_id": str(sr.employee_id),
        "period_year": sr.period_year,
        "period_month": sr.period_month,
        "base_monthly": str(sr.base_monthly),
        "working_days": sr.working_days,
        "days_present": str(sr.days_present),
        "days_on_leave": str(sr.days_on_leave),
        "gross_amount": str(sr.gross_amount),
        "deductions": str(sr.deductions),
        "net_amount": str(sr.net_amount),
        "total_paid": str(sr.total_paid),
        "balance": str(sr.balance),
        "status": sr.status,
        "approved_by_id": str(sr.approved_by_id) if sr.approved_by_id else None,
        "approved_at": _to_epoch_ms(sr.approved_at),
        "created_at": _to_epoch_ms(sr.created_at),
        "updated_at": _to_epoch_ms(sr.updated_at),
    }


def serialize_employee(e: Employee) -> Dict[str, Any]:
    return {
        "id": str(e.id),
        "name": e.name,
        "email": e.email,
        "phone": e.phone,
        "is_active": e.is_active,
        "created_at": _to_epoch_ms(e.created_at),
    }


def serialize_employee_contract(c: EmployeeContract) -> Dict[str, Any]:
    # base_monthly intentionally excluded — salary data stays
    # server-side; salary_records already carry the amounts.
    return {
        "id": str(c.id),
        "employee_id": str(c.employee_id),
        "department": c.department,
        "position": c.position,
        "employment_type": c.employment_type,
        "date_hired": c.date_hired.isoformat() if c.date_hired else None,
        "check_in_time": c.check_in_time.isoformat() if c.check_in_time else None,
        "late_threshold_mins": c.late_threshold_mins,
        "working_days_per_week": c.working_days_per_week,
        "leave_pay_policy": c.leave_pay_policy,
        "is_active": c.is_active,
        "created_at": _to_epoch_ms(c.created_at),
        "updated_at": _to_epoch_ms(c.updated_at),
    }


def serialize_salary_payment(sp: SalaryPayment) -> Dict[str, Any]:
    return {
        "id": str(sp.id),
        "client_id": str(sp.client_id) if sp.client_id else None,
        "salary_record_id": str(sp.salary_record_id),
        "amount": str(sp.amount),
        "payment_method": sp.payment_method,
        "reference": sp.reference,
        "notes": sp.notes,
        "paid_by_id": str(sp.paid_by_id) if sp.paid_by_id else None,
        "paid_at": _to_epoch_ms(sp.paid_at),
    }


def get_table_changes(
    model_cls,
    serializer,
    since_dt: Optional[datetime],
    has_updated_at: bool = False,
    queryset_fn=None,
    created_field: str = "created_at",
    updated_field: str = "updated_at",
) -> Dict[str, Any]:
    def base_qs():
        qs = model_cls.objects.all()
        if queryset_fn:
            qs = queryset_fn(qs)
        return qs

    if not since_dt:
        all_objs = list(base_qs())
        return {
            "created": [serializer(obj) for obj in all_objs],
            "updated": [],
            "deleted": [],
        }

    if has_updated_at:
        created_objs = list(base_qs().filter(**{f"{created_field}__gt": since_dt}))
        updated_objs = list(
            base_qs().filter(**{f"{updated_field}__gt": since_dt, f"{created_field}__lte": since_dt})
        )
        return {
            "created": [serializer(obj) for obj in created_objs],
            "updated": [serializer(obj) for obj in updated_objs],
            "deleted": [],
        }
    else:
        created_objs = list(base_qs().filter(**{f"{created_field}__gt": since_dt}))
        return {
            "created": [serializer(obj) for obj in created_objs],
            "updated": [],
            "deleted": [],
        }


# Tables exposed via pullChanges and the permission required to
# receive each one's changes. Users without a table's permission get
# an empty change set for it (not an error), so partially-privileged
# staff can still sync the data they need.
TABLE_PERMISSIONS = {
    "products":          "inventory.product.view",
    "categories":        "inventory.product.view",
    "menu_categories":   "pos.create_order",
    "menu_items":        "pos.create_order",
    "pos_sessions":      "pos.view_orders",
    "receipts":          "pos.view_orders",
    "orders":            "pos.view_orders",
    "order_items":       "pos.view_orders",
    "payments":          "pos.view_payments",
    "credit_accounts":   "pos.view_payments",
    "cash_movements":    "pos.cash_movement",
    "expenses":          "expenses.view",
    "expense_payments":  "expenses.view",
    "stock_movements":   "inventory.stock.view",
    "stock_movement_reasons": "inventory.stock.view",
    "stock_reconciliations": "inventory.stock.adjust",
    "attendance_records": "hr.view_attendance",
    "leave_requests":     "hr.view_leave",
    "salary_records":     "hr.view_salary",
    "salary_payments":    "hr.view_salary",
    "employees":          "employee.view",
    "employee_contracts": "hr.view_contracts",
}

_EMPTY_CHANGES = {"created": [], "updated": [], "deleted": []}


def _with_stock(qs):
    """Annotate products with IN/OUT movement sums so
    serialize_product doesn't hit Product.current_stock
    (2 aggregate queries per product)."""
    return qs.annotate(
        _stock_in=Coalesce(
            Sum("movements__quantity",
                filter=Q(movements__movement_type=StockMovement.IN)),
            Value(0), output_field=DecimalField(),
        ),
        _stock_out=Coalesce(
            Sum("movements__quantity",
                filter=Q(movements__movement_type=StockMovement.OUT)),
            Value(0), output_field=DecimalField(),
        ),
    )


def _expenses_prefetch(qs):
    """Batch supplier + payments for serialize_expense."""
    return qs.select_related("supplier").prefetch_related("payments")


def _reasons_prefetch(qs):
    """Batch reason BOM rows for serialize_stock_movement_reason."""
    return qs.prefetch_related("reason_products")


def _reconciliations_prefetch(qs):
    """Batch product for serialize_stock_reconciliation."""
    return qs.select_related("product")


def _menu_items_prefetch(qs):
    """Batch menu item links and recipe rows for serialize_menu_item."""
    return qs.select_related("product", "stock_reason").prefetch_related(
        "ingredients__product"
    )


def _user_permission_codes(user) -> set:
    """Return the set of permission codes for the user, or {'*'} for Admin."""
    if user is None:
        return set()
    if user.roles.filter(name__iexact="Admin").exists():
        return {"*"}
    from employees.models import RolePermission
    return set(
        RolePermission.objects
        .filter(role__in=user.roles.all())
        .values_list("permission__code", flat=True)
    )


def extract_pull_changes(
    last_pulled_at: Optional[float],
    user=None,
    permission_codes=None,
) -> Dict[str, Any]:
    since_dt = _parse_timestamp(last_pulled_at)
    # Prefer the middleware's per-request cached permission codes;
    # fall back to a fresh DB lookup when called without a request
    # context (e.g. tests, management commands).
    if permission_codes is not None:
        perms = set(permission_codes)
    else:
        perms = _user_permission_codes(user)

    def allowed(table: str) -> bool:
        return "*" in perms or TABLE_PERMISSIONS[table] in perms

    changes = {
        "products": get_table_changes(Product, serialize_product, since_dt, has_updated_at=True, queryset_fn=_with_stock) if allowed("products") else dict(_EMPTY_CHANGES),
        # Category has no created_at column — updated_at is the only
        # timestamp, so it doubles as the change marker. All deltas
        # arrive via the "created" channel (updated channel stays
        # empty); clients upsert by id either way.
        "categories": get_table_changes(Category, serialize_category, since_dt, has_updated_at=True, created_field="updated_at") if allowed("categories") else dict(_EMPTY_CHANGES),
        "menu_categories": get_table_changes(MenuCategory, serialize_menu_category, since_dt, has_updated_at=True) if allowed("menu_categories") else dict(_EMPTY_CHANGES),
        "menu_items": get_table_changes(MenuItem, serialize_menu_item, since_dt, has_updated_at=True, queryset_fn=_menu_items_prefetch) if allowed("menu_items") else dict(_EMPTY_CHANGES),
        "pos_sessions": get_table_changes(POSSession, serialize_pos_session, since_dt, has_updated_at=True, created_field="opened_at", updated_field="closed_at") if allowed("pos_sessions") else dict(_EMPTY_CHANGES),
        "receipts": get_table_changes(Receipt, serialize_receipt, since_dt, has_updated_at=True) if allowed("receipts") else dict(_EMPTY_CHANGES),
        "orders": get_table_changes(Order, serialize_order, since_dt, has_updated_at=False) if allowed("orders") else dict(_EMPTY_CHANGES),
        "order_items": get_table_changes(OrderItem, serialize_order_item, since_dt, has_updated_at=False) if allowed("order_items") else dict(_EMPTY_CHANGES),
        "payments": get_table_changes(Payment, serialize_payment, since_dt, has_updated_at=False) if allowed("payments") else dict(_EMPTY_CHANGES),
        "credit_accounts": get_table_changes(CreditAccount, serialize_credit_account, since_dt, has_updated_at=True) if allowed("credit_accounts") else dict(_EMPTY_CHANGES),
        "cash_movements": get_table_changes(CashMovement, serialize_cash_movement, since_dt, has_updated_at=False) if allowed("cash_movements") else dict(_EMPTY_CHANGES),
        "expenses": get_table_changes(ExpenseItem, serialize_expense, since_dt, has_updated_at=False, queryset_fn=_expenses_prefetch) if allowed("expenses") else dict(_EMPTY_CHANGES),
        "expense_payments": get_table_changes(ExpensePayment, serialize_expense_payment, since_dt, has_updated_at=False, created_field="paid_at") if allowed("expense_payments") else dict(_EMPTY_CHANGES),
        "stock_movements": get_table_changes(StockMovement, serialize_stock_movement, since_dt, has_updated_at=False) if allowed("stock_movements") else dict(_EMPTY_CHANGES),
        "stock_movement_reasons": get_table_changes(StockMovementReason, serialize_stock_movement_reason, since_dt, has_updated_at=True, queryset_fn=_reasons_prefetch) if allowed("stock_movement_reasons") else dict(_EMPTY_CHANGES),
        "stock_reconciliations": get_table_changes(StockReconciliation, serialize_stock_reconciliation, since_dt, has_updated_at=True, queryset_fn=_reconciliations_prefetch, created_field="counted_at") if allowed("stock_reconciliations") else dict(_EMPTY_CHANGES),
        "attendance_records": get_table_changes(AttendanceRecord, serialize_attendance_record, since_dt, has_updated_at=True) if allowed("attendance_records") else dict(_EMPTY_CHANGES),
        "leave_requests": get_table_changes(LeaveRequest, serialize_leave_request, since_dt, has_updated_at=True) if allowed("leave_requests") else dict(_EMPTY_CHANGES),
        "salary_records": get_table_changes(SalaryRecord, serialize_salary_record, since_dt, has_updated_at=True) if allowed("salary_records") else dict(_EMPTY_CHANGES),
        "salary_payments": get_table_changes(SalaryPayment, serialize_salary_payment, since_dt, has_updated_at=False, created_field="paid_at") if allowed("salary_payments") else dict(_EMPTY_CHANGES),
        "employees": get_table_changes(Employee, serialize_employee, since_dt, has_updated_at=False) if allowed("employees") else dict(_EMPTY_CHANGES),
        "employee_contracts": get_table_changes(EmployeeContract, serialize_employee_contract, since_dt, has_updated_at=True) if allowed("employee_contracts") else dict(_EMPTY_CHANGES),
    }

    current_timestamp = float(int(datetime.now(timezone.utc).timestamp() * 1000))

    return {
        "changes": changes,
        "timestamp": current_timestamp,
    }
