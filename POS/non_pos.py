# POS/non_pos.py
#
# Non-POS sales reconciliation: a supervisor records the actual sales total
# while kitchen/production stock OUT movements (sale-related reasons such as
# KITCHEN or custom production reasons) supply the COGS. Recipes linked to the stock reason are used
# to infer which menu items the stock could have produced; when several recipes
# explain the same stock usage we average the implied outcomes and flag the
# receipt with a variance warning instead of blocking the sale.

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from employees.models import Employee
from inventory.models import StockMovement, StockMovementReason

from .models import (
    MenuItem,
    Order,
    POSSession,
    POSStockMovement,
    Receipt,
)
from .services import TWO, submit_pos_order

QTY_TOL = Decimal("0.001")
NON_POS_ITEM_NAME = "Non-POS Sale"
NON_POS_ITEM_EMOJI = "🧾"


def _dec(value) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _money(value) -> Decimal:
    return _dec(value).quantize(TWO, rounding=ROUND_HALF_UP)


def _qty(value) -> Decimal:
    return _dec(value).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def _mean(values):
    values = list(values)
    if not values:
        return Decimal("0")
    return sum(values, Decimal("0")) / Decimal(len(values))


def _linked_recipes(reason):
    """
    Menu items whose stock_reason is `reason` and that have at least one
    ingredient row. These are the candidate "what was sold" explanations for
    stock that left under this reason.
    """
    items = (
        MenuItem.objects
        .filter(stock_reason=reason, is_available=True)
        .prefetch_related("ingredients__product")
        .order_by("name")
    )
    candidates = []
    for menu_item in items:
        ingredients = {}
        for ing in menu_item.ingredients.all():
            qty = _dec(ing.quantity)
            if qty > 0:
                ingredients[ing.product_id] = qty
        if not ingredients:
            continue
        candidates.append({
            "menu_item": menu_item,
            "name": menu_item.name,
            "price": _dec(menu_item.price),
            "ingredients": ingredients,
        })
    return candidates


def _net_usage(movements, return_movements=None):
    """
    Aggregate OUT movements into per-product usage, netting kitchen balance
    returns (IN movements linked via balance_return_for) so inference uses
    net consumption. Returns (usage, products_map, movement_ids).
    """
    usage = defaultdict(Decimal)
    products_map = {}
    movement_ids = []

    for movement in movements:
        if movement.movement_type != StockMovement.OUT:
            raise ValidationError("Only OUT stock movements can be reconciled.")
        movement_ids.append(movement.id)
        usage[movement.product_id] += _dec(movement.quantity)
        products_map[movement.product_id] = movement.product

    if return_movements:
        for movement in return_movements:
            if movement.movement_type != StockMovement.IN:
                continue
            pid = movement.product_id
            net = usage.get(pid, Decimal("0")) - _dec(movement.quantity)
            if net <= 0:
                usage.pop(pid, None)
            else:
                usage[pid] = net

    if not usage:
        raise ValidationError("No stock usage found for reconciliation.")
    return usage, products_map, movement_ids


def infer_sales_from_stock_usage(
    *,
    reason,
    movements,
    actual_total=None,
    return_movements=None,
):
    """
    Infer sales from sale-related stock OUT movements.

    For every linked recipe we compute the quantity of that menu item the
    recorded stock usage could represent if it were the only thing sold. When
    all consistent recipes imply the same revenue the result is treated as
    exact (the system may still pick one representative item). When revenues
    differ we average the implied revenue/quantity and mark the result as
    ambiguous so the caller can save with a variance warning.
    """
    usage, products_map, movement_ids = _net_usage(movements, return_movements)

    candidates = _linked_recipes(reason)
    if not candidates:
        raise ValidationError(
            f"No recipe menu items are linked to stock reason '{reason.code}'."
        )

    return _infer_from_usage(
        reason=reason,
        usage=usage,
        products_map=products_map,
        movement_ids=movement_ids,
        candidates=candidates,
        actual_total=actual_total,
    )


def _infer_from_usage(
    *,
    reason,
    usage,
    products_map,
    movement_ids,
    candidates,
    actual_total=None,
):
    used_product_ids = set(usage.keys())
    consistent = []

    for candidate in candidates:
        recipe_product_ids = set(candidate["ingredients"].keys())
        # Every product that left stock must be explainable by this recipe.
        if not used_product_ids.issubset(recipe_product_ids):
            continue

        implied_quantities = []
        for product_id in used_product_ids:
            per_unit = candidate["ingredients"].get(product_id)
            if not per_unit or per_unit <= 0:
                continue
            implied_quantities.append(usage[product_id] / per_unit)

        if not implied_quantities:
            continue

        q_min = min(implied_quantities)
        q_max = max(implied_quantities)
        tolerance = (q_max * QTY_TOL) + Decimal("0.000001")
        if (q_max - q_min) > tolerance:
            # The recorded products imply different quantities for this
            # recipe, so it cannot explain the usage on its own.
            continue

        quantity = _mean(implied_quantities)
        revenue = _money(quantity * candidate["price"])
        consistent.append({
            **candidate,
            "quantity": quantity,
            "revenue": revenue,
        })

    if not consistent:
        raise ValidationError(
            "Stock usage cannot be matched to any recipe linked to "
            f"'{reason.code}'. Check the recipes and recorded quantities."
        )

    revenues = [c["revenue"] for c in consistent]
    revenue_spread = max(revenues) - min(revenues)
    invariant = revenue_spread <= TWO

    if invariant:
        estimated_revenue = _money(revenues[0])
        estimated_quantity = _qty(_mean(c["quantity"] for c in consistent))
        assumed = len(consistent) > 1
        ambiguous = False
    else:
        # Average the implied outcomes across the recipes that could explain
        # the stock usage. The receipt is still saved, but flagged so the
        # variance against the entered sales total is visible.
        estimated_revenue = _money(_mean(revenues))
        estimated_quantity = _qty(_mean(c["quantity"] for c in consistent))
        assumed = True
        ambiguous = True

    implied_cogs, uncosted_products, usage_rows = _usage_rows_and_cogs(
        usage, products_map
    )

    inferred_items = [
        {
            "menu_item_id": c["menu_item"].id,
            "name": c["name"],
            "quantity": _qty(c["quantity"]),
            "price": _money(c["price"]),
            "line_total": _money(c["quantity"] * c["price"]),
            "assumed": assumed,
        }
        for c in consistent
    ]

    variance = None
    if actual_total is not None:
        variance = _money(estimated_revenue - _money(actual_total))

    return {
        "reason_id": reason.id,
        "reason_code": reason.code,
        "movement_ids": movement_ids,
        "usage": usage_rows,
        "inferred_items": inferred_items,
        "estimated_revenue": estimated_revenue,
        "estimated_quantity": estimated_quantity,
        "implied_cogs": implied_cogs,
        "assumed": assumed,
        "ambiguous": ambiguous,
        "invariant": invariant,
        "variance": variance,
        "uncosted_products": uncosted_products,
    }


def _usage_rows_and_cogs(usage, products_map):
    """
    Build the stock-usage report rows and total implied COGS for a net
    usage map. Returns (implied_cogs, uncosted_products, usage_rows).
    """
    implied_cogs = Decimal("0.00")
    uncosted_products = []
    usage_rows = []
    for product_id, quantity in usage.items():
        product = products_map[product_id]
        cost = _dec(product.cost_per_unit)
        extended = _money(quantity * cost)
        implied_cogs += extended
        if product.cost_per_unit is None and quantity > 0:
            uncosted_products.append(product.name)
        usage_rows.append({
            "product_id": product_id,
            "name": product.name,
            "unit": product.unit,
            "quantity": _qty(quantity),
            "cost_per_unit": _money(product.cost_per_unit) if product.cost_per_unit is not None else None,
            "extended_cost": extended,
        })
    return (
        _money(implied_cogs),
        uncosted_products,
        sorted(usage_rows, key=lambda row: row["name"]),
    )


# ============================================================
# AUTO MODE (all sale-related reasons)
# ============================================================

def _direct_reason_matches(menu_item, reason):
    """
    A direct-product menu item stamps its stock movements with its
    stock_reason override, falling back to the SALE system reason when the
    override is unset, inactive, or not valid for stock OUT (mirrors
    POS.services._resolve_reason_obj).
    """
    override = menu_item.stock_reason
    if override is not None and override.is_active and override.applies_to_out:
        return override.id == reason.id
    return reason.code == StockMovement.SALE


def _direct_menu_items(used_product_ids):
    if not used_product_ids:
        return []
    return list(
        MenuItem.objects
        .filter(product_id__in=used_product_ids, is_available=True)
        .select_related("product", "stock_reason")
    )


def _infer_recipe_group(*, reason, usage, products_map, movement_ids, actual_total=None):
    candidates = _linked_recipes(reason)
    if not candidates:
        raise ValidationError(
            f"No recipe menu items are linked to stock reason '{reason.code}'."
        )
    return _infer_from_usage(
        reason=reason,
        usage=usage,
        products_map=products_map,
        movement_ids=movement_ids,
        candidates=candidates,
        actual_total=actual_total,
    )


def _infer_direct_group(*, reason, usage, products_map, movement_ids, actual_total=None):
    """
    Direct-sale inference: each used product maps 1:1 to the menu item whose
    linked product it is (MenuItem.product is OneToOne), so quantity and
    revenue are exact — no recipe averaging.
    """
    used_product_ids = set(usage.keys())
    by_product = {}
    for menu_item in _direct_menu_items(used_product_ids):
        if _direct_reason_matches(menu_item, reason):
            by_product[menu_item.product_id] = menu_item

    inferred_items = []
    estimated_revenue = Decimal("0")
    unmatched = []
    for product_id, quantity in usage.items():
        menu_item = by_product.get(product_id)
        if menu_item is None:
            unmatched.append(products_map[product_id].name)
            continue
        price = _money(_dec(menu_item.price))
        line_total = _money(quantity * price)
        estimated_revenue += line_total
        inferred_items.append({
            "menu_item_id": menu_item.id,
            "name": menu_item.name,
            "quantity": _qty(quantity),
            "price": price,
            "line_total": line_total,
            "assumed": False,
        })

    if unmatched:
        raise ValidationError(
            f"No direct-sale menu item is linked to product(s) "
            f"{', '.join(sorted(unmatched))} for stock reason '{reason.code}'."
        )

    implied_cogs, uncosted_products, usage_rows = _usage_rows_and_cogs(
        usage, products_map
    )
    estimated_revenue = _money(estimated_revenue)
    estimated_quantity = _qty(sum(usage.values(), Decimal("0")))
    variance = None
    if actual_total is not None:
        variance = _money(estimated_revenue - _money(actual_total))

    return {
        "reason_id": reason.id,
        "reason_code": reason.code,
        "movement_ids": movement_ids,
        "usage": usage_rows,
        "inferred_items": inferred_items,
        "estimated_revenue": estimated_revenue,
        "estimated_quantity": estimated_quantity,
        "implied_cogs": implied_cogs,
        "assumed": False,
        "ambiguous": False,
        "invariant": True,
        "variance": variance,
        "uncosted_products": uncosted_products,
    }


def _infer_reason_group(*, reason, movements, return_movements=None, actual_total=None):
    """
    Infer sales for one stock reason's movements, honouring its
    consumption_type: RECIPE -> linked recipes, DIRECT -> direct product
    menu items, MIXED -> try recipes first, then direct.
    """
    usage, products_map, movement_ids = _net_usage(movements, return_movements)
    ctype = getattr(reason, "consumption_type", "MIXED") or "MIXED"

    if ctype == "DIRECT":
        return _infer_direct_group(
            reason=reason, usage=usage, products_map=products_map,
            movement_ids=movement_ids, actual_total=actual_total,
        )
    if ctype == "RECIPE":
        return _infer_recipe_group(
            reason=reason, usage=usage, products_map=products_map,
            movement_ids=movement_ids, actual_total=actual_total,
        )

    try:
        return _infer_recipe_group(
            reason=reason, usage=usage, products_map=products_map,
            movement_ids=movement_ids, actual_total=actual_total,
        )
    except ValidationError as recipe_error:
        try:
            return _infer_direct_group(
                reason=reason, usage=usage, products_map=products_map,
                movement_ids=movement_ids, actual_total=actual_total,
            )
        except ValidationError:
            raise ValidationError(
                f"Stock usage for reason '{reason.code}' matches neither its "
                f"recipes nor its direct products. Recipe match failed: "
                f"{recipe_error}"
            )


def _merge_inferences(results, actual_total=None):
    """
    Merge per-reason inference results into one sale-level result. Revenue
    and COGS are summed; variance is computed once against the entered total.
    """
    usage_by_product = {}
    inferred_items = []
    uncosted_products = []
    movement_ids = []
    implied_cogs = Decimal("0.00")
    estimated_revenue = Decimal("0")
    estimated_quantity = Decimal("0")

    for result in results:
        implied_cogs += result["implied_cogs"]
        estimated_revenue += result["estimated_revenue"]
        estimated_quantity += result["estimated_quantity"]
        movement_ids.extend(result["movement_ids"])
        inferred_items.extend(result["inferred_items"])
        for name in result["uncosted_products"]:
            if name not in uncosted_products:
                uncosted_products.append(name)
        for row in result["usage"]:
            pid = row["product_id"]
            if pid in usage_by_product:
                existing = usage_by_product[pid]
                existing["quantity"] += row["quantity"]
                existing["extended_cost"] += row["extended_cost"]
            else:
                usage_by_product[pid] = dict(row)

    usage_rows = sorted(usage_by_product.values(), key=lambda row: row["name"])
    estimated_revenue = _money(estimated_revenue)
    variance = None
    if actual_total is not None:
        variance = _money(estimated_revenue - _money(actual_total))

    return {
        "reason_id": None,
        "reason_code": "AUTO",
        "movement_ids": movement_ids,
        "usage": usage_rows,
        "inferred_items": inferred_items,
        "estimated_revenue": estimated_revenue,
        "estimated_quantity": _qty(estimated_quantity),
        "implied_cogs": _money(implied_cogs),
        "assumed": any(r["assumed"] for r in results),
        "ambiguous": any(r["ambiguous"] for r in results),
        "invariant": all(r["invariant"] for r in results),
        "variance": variance,
        "uncosted_products": uncosted_products,
    }


def infer_sales_auto(*, movements, reasons, actual_total=None, return_movements=None):
    """
    Auto-mode inference: group OUT movements by stock reason, infer sales
    per reason (RECIPE/DIRECT/MIXED), and merge into one sale-level result.
    `reasons` maps reason_id -> StockMovementReason for the movements.
    """
    groups = defaultdict(list)
    for movement in movements:
        groups[movement.reason_id].append(movement)

    returns_by_reason = defaultdict(list)
    for movement in return_movements or []:
        if movement.balance_return_for_id:
            returns_by_reason[movement.balance_return_for_id].append(movement)

    results = []
    for reason_id, group_movements in groups.items():
        reason = reasons.get(reason_id)
        if reason is None:
            raise ValidationError(
                "Stock movements must use a sale-related stock reason."
            )
        results.append(_infer_reason_group(
            reason=reason,
            movements=group_movements,
            return_movements=returns_by_reason.get(reason_id, []),
            actual_total=None,
        ))

    if not results:
        raise ValidationError("No stock usage found for reconciliation.")
    return _merge_inferences(results, actual_total=actual_total)


def get_unreconciled_usage(
    *,
    reason=None,
    movement_ids=None,
    occurred_after=None,
    occurred_before=None,
):
    """
    OUT movements that have not been attached to a POS receipt yet. POS order
    deductions are stamped with receipt/order_item, so receipt__isnull keeps
    them out of the kitchen-usage pool.

    When neither `reason` nor `movement_ids` is given, auto mode reconciles
    every active sale-related OUT reason (DIRECT + RECIPE + MIXED).
    """
    qs = (
        StockMovement.objects
        .filter(movement_type=StockMovement.OUT, receipt__isnull=True)
        .select_related("product", "reason")
        .order_by("occurred_at", "id")
    )

    if movement_ids:
        requested = {int(mid) for mid in movement_ids}
        qs = qs.filter(id__in=requested)
        found = {m.id for m in qs}
        missing = requested - found
        if missing:
            raise ValidationError(
                "One or more stock movements are already reconciled, invalid, "
                f"or not OUT movements: {sorted(missing)}"
            )
    elif reason is not None:
        if not reason.is_sale_related:
            raise ValidationError(
                f"Stock reason '{reason.code}' is not sale-related."
            )
        qs = qs.filter(reason=reason)
    else:
        # Auto mode: every active sale-related OUT reason.
        qs = qs.filter(
            reason__is_sale_related=True,
            reason__is_active=True,
            reason__applies_to_out=True,
        )

    if occurred_after is not None:
        qs = qs.filter(occurred_at__gte=occurred_after)
    if occurred_before is not None:
        qs = qs.filter(occurred_at__lte=occurred_before)

    movements = list(qs)
    if not movements:
        raise ValidationError("No unreconciled stock usage found.")
    return movements


def _resolve_reason(movements, reason=None):
    if reason is not None:
        for movement in movements:
            if movement.reason_id != reason.id:
                raise ValidationError(
                    "All selected stock movements must use the provided "
                    "stock reason."
                )
        return reason

    reason_ids = {m.reason_id for m in movements if m.reason_id}
    if len(reason_ids) != 1:
        raise ValidationError(
            "Selected stock movements must share a single sale-related "
            "stock reason."
        )
    resolved = movements[0].reason
    if resolved is None or not resolved.is_sale_related:
        raise ValidationError(
            "Stock movements must use a sale-related stock reason."
        )
    return resolved


def _get_or_create_non_pos_item():
    item = (
        MenuItem.objects
        .filter(name=NON_POS_ITEM_NAME, product__isnull=True)
        .order_by("id")
        .first()
    )
    if item is None:
        item = MenuItem.objects.create(
            name=NON_POS_ITEM_NAME,
            emoji=NON_POS_ITEM_EMOJI,
            price=Decimal("0.00"),
            is_available=True,
            category=MenuItem.OTHER,
            product=None,
            stock_reason=None,
        )
    return item


@transaction.atomic
def submit_non_pos_sale(
    *,
    session: POSSession,
    created_by: Employee,
    total_amount,
    stock_reason=None,
    stock_movement_ids=None,
    occurred_after=None,
    occurred_before=None,
    discount=0,
    table_note="",
    client_id=None,
    order_client_id=None,
    allow_variance=True,
):
    """
    Create one POS receipt for a non-itemized sale.

    Revenue comes from `total_amount`; COGS comes from the linked
    sale-related stock OUT movements (kitchen/production usage). The stock
    movements are attached to the receipt so they cannot be reconciled twice.
    """
    total = _money(total_amount)
    if total <= 0:
        raise ValidationError("total_amount must be greater than zero.")
    net_total = _money(total - _dec(discount))

    movements = get_unreconciled_usage(
        reason=stock_reason,
        movement_ids=stock_movement_ids,
        occurred_after=occurred_after,
        occurred_before=occurred_before,
    )
    auto_mode = stock_reason is None and not stock_movement_ids

    if auto_mode:
        reason_ids = {m.reason_id for m in movements if m.reason_id}
        reasons = {
            r.id: r
            for r in StockMovementReason.objects.filter(id__in=reason_ids)
        }
        reason = None
    else:
        reason = _resolve_reason(movements, reason=stock_reason)
        reason_ids = {reason.id}
        reasons = {reason.id: reason}

    occ_times = [m.occurred_at for m in movements if m.occurred_at]
    return_movements = []
    if occ_times:
        lo, hi = min(occ_times), max(occ_times)
        return_movements = list(
            StockMovement.objects
            .filter(
                movement_type=StockMovement.IN,
                balance_return_for_id__in=reason_ids,
                receipt__isnull=True,
                occurred_at__gte=lo,
                occurred_at__lte=hi,
            )
            .select_related("product", "balance_return_for")
        )

    if auto_mode:
        inference = infer_sales_auto(
            movements=movements,
            reasons=reasons,
            actual_total=net_total,
            return_movements=return_movements,
        )
    else:
        inference = infer_sales_from_stock_usage(
            reason=reason,
            movements=movements,
            actual_total=net_total,
            return_movements=return_movements,
        )

    variance = inference.get("variance")
    if variance is not None and abs(variance) > TWO and not allow_variance:
        raise ValidationError(
            f"Estimated sales {inference['estimated_revenue']} differ from "
            f"entered total {net_total} by {variance}. Pass allow_variance=True "
            "to save anyway."
        )

    if client_id:
        existing = Receipt.objects.filter(client_id=client_id).first()
        if existing is not None:
            return {
                "receipt": existing,
                "inference": inference,
                "already_existed": True,
            }

    non_pos_item = _get_or_create_non_pos_item()
    receipt = submit_pos_order(
        created_by=created_by,
        session=session,
        items=[{
            "menu_item_id": non_pos_item.id,
            "quantity": 1,
            "final_price": total,
            "price_override_reason": "Non-POS sale",
        }],
        discount=discount,
        table_note=table_note,
        client_id=client_id,
        order_client_id=order_client_id,
        emit_stock=False,
    )

    # submit_order snapshots COGS from order lines; for a non-itemized sale
    # the authoritative COGS is the cost of the stock that actually left.
    receipt.cogs = inference["implied_cogs"]
    receipt.save(update_fields=["cogs", "updated_at"])

    movement_ids = [m.id for m in movements]
    StockMovement.objects.filter(id__in=movement_ids).update(
        receipt=receipt,
        group_id=str(receipt.id),
    )

    order = (
        Order.objects
        .filter(receipt=receipt)
        .order_by("-created_at")
        .first()
    )
    order_item = order.items.order_by("id").first() if order else None

    products_map = {m.product_id: m.product for m in movements}
    for row in inference["usage"]:
        product = products_map.get(row["product_id"])
        if product is None:
            continue
        POSStockMovement.objects.create(
            receipt=receipt,
            product=product,
            quantity=row["quantity"],
            deducted_from_inventory=False,
            notes=f"Linked stock usage ({reason.code if reason else 'AUTO'})",
            performed_by=created_by,
            menu_item=None,
            order_item=order_item,
        )

    return {
        "receipt": receipt,
        "inference": inference,
        "already_existed": False,
    }
