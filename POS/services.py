# POS/services.py

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum, Q, DecimalField
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import slugify

from employees.models import Employee
from inventory.models import Product, StockMovement, ReasonProduct, StockMovementReason
from inventory.services import remove_stock, get_system_reason
from inventory.models import Product as InventoryProduct

from .models import (
    POSSession,
    Receipt,
    Order,
    OrderItem,
    Payment,
    CreditAccount,
    POSStockMovement,
    MenuCategory,
    MenuItem,
    MenuItemIngredient,
    CashMovement,
)

TWO = Decimal("0.01")


def _resolve_by_pk_or_client_id(model, value):
    """Resolve either a server primary key or an offline client UUID."""
    if value in (None, ""):
        return None
    try:
        return model.objects.get(pk=int(value))
    except (ValueError, TypeError, model.DoesNotExist):
        if any(field.name == "client_id" for field in model._meta.fields):
            return model.objects.filter(client_id=str(value)).first()
        return None


DEFAULT_MENU_CATEGORIES = [
    (MenuItem.FOOD, "Food"),
    (MenuItem.DRINKS, "Drinks"),
    (MenuItem.SNACKS, "Snacks"),
    (MenuItem.OTHER, "Other"),
]


def _normalize_category_key(value: str) -> str:
    key = slugify((value or "").strip())[:80]
    if not key:
        raise ValidationError("Category name is required.")
    return key


def _label_from_category(value: str) -> str:
    return " ".join(part.capitalize() for part in value.replace("-", " ").split())


def ensure_default_menu_categories() -> None:
    for key, label in DEFAULT_MENU_CATEGORIES:
        MenuCategory.objects.get_or_create(
            key=key,
            defaults={"label": label},
        )


def create_menu_category(*, name: str) -> MenuCategory:
    label = (name or "").strip()
    key = _normalize_category_key(label)
    if not label:
        raise ValidationError("Category name is required.")

    category, _ = MenuCategory.objects.get_or_create(
        key=key,
        defaults={"label": label[:100]},
    )
    return category


def resolve_menu_category(value: str | None) -> MenuCategory:
    ensure_default_menu_categories()
    raw = value or MenuItem.OTHER
    key = _normalize_category_key(raw)

    category = MenuCategory.objects.filter(key=key).first()
    if category:
        return category

    label = _label_from_category(key)
    category, _ = MenuCategory.objects.get_or_create(
        key=key,
        defaults={"label": label[:100]},
    )
    return category


def _get_or_create_default_price_list():
    from .models import PriceList
    price_list, _ = PriceList.objects.get_or_create(
        is_default=True,
        defaults={"name": "Default Price List"},
    )
    return price_list


def _sync_price_list_item(menu_item: MenuItem) -> None:
    if menu_item.product_id is None:
        return

    from .models import PriceListItem

    price_list = _get_or_create_default_price_list()

    PriceListItem.objects.update_or_create(
        price_list=price_list,
        product_id=menu_item.product_id,
        defaults={
            "product_name":  menu_item.name,
            "selling_price": menu_item.price,
        },
    )


# =============================== POS SESSION ===============================

def open_pos_session(
    *,
    employee: Employee,
    opening_cash: Decimal | float | str = 0,
    client_id: str | None = None,
    return_created: bool = False,
) -> POSSession | tuple[POSSession, bool]:

    if client_id:
        existing = POSSession.objects.filter(client_id=client_id).first()
        if existing:
            return (existing, False) if return_created else existing

    if POSSession.objects.filter(employee=employee, is_active=True).exists():
        raise ValidationError("Employee already has an active POS session.")

    session = POSSession(
        employee=employee,
        opening_cash=Decimal(str(opening_cash)),
        client_id=client_id,
    )
    session.full_clean()
    session.save()
    return (session, True) if return_created else session


def close_pos_session(
    *,
    session_id: int | None = None,
    session: POSSession | None = None,
    closing_cash: Decimal | float | str,
    return_created: bool = False,
) -> POSSession | tuple[POSSession, bool]:

    if session is None:
        session = get_object_or_404(POSSession, id=session_id)

    if not session.is_active:
        if return_created:
            return session, False
        raise ValidationError("POS session is already closed.")

    session.closing_cash = Decimal(str(closing_cash))
    session.closed_at    = timezone.now()
    session.is_active    = False
    session.full_clean()
    session.save()
    return (session, True) if return_created else session


# =============================== RECEIPT ===============================

@transaction.atomic
def create_receipt(
    *,
    session: POSSession,
    created_by: Employee,
    discount: Decimal | float | str = 0,
    table_note: str = "",
    client_id: str | None = None,
) -> tuple[Receipt, bool]:
    if client_id:
        existing = Receipt.objects.filter(client_id=client_id).first()
        if existing:
            return existing, False

    receipt = Receipt(
        receipt_number="PENDING",
        session=session,
        created_by=created_by,
        discount=Decimal(str(discount)),
        table_note=table_note,
        client_id=client_id,
        status=Receipt.DRAFT,
    )
    receipt.save()
    receipt.receipt_number = (
        f"RCP-{datetime.now().strftime('%Y%m%d')}-{str(receipt.id).zfill(4)}"
    )
    receipt.save(update_fields=["receipt_number"])
    return receipt, True


@transaction.atomic
def delete_draft_receipt(
    *,
    receipt_id: int,
    deleted_by: Employee,
) -> bool:
    receipt = Receipt.objects.select_for_update().get(pk=receipt_id)

    if receipt.created_by_id != deleted_by.id and not deleted_by.is_superuser:
        raise ValidationError("You can only delete your own draft receipts.")

    if receipt.status != Receipt.DRAFT:
        raise ValidationError("Only draft receipts can be deleted.")

    if receipt.submitted_at is not None:
        raise ValidationError("Submitted receipts cannot be deleted.")

    if receipt.payments.exists():
        raise ValidationError("Receipts with payments cannot be deleted.")

    if CreditAccount.objects.filter(receipt=receipt).exists():
        raise ValidationError("Receipts with credit accounts cannot be deleted.")

    receipt.delete()
    return True


# =============================== ORDERS ===============================

@transaction.atomic
def create_order(
    *,
    receipt: Receipt,
    created_by: Employee,
    client_id: str | None = None,
) -> tuple[Order, bool]:
    if client_id:
        existing = Order.objects.filter(client_id=client_id).first()
        if existing:
            return existing, False

    order = Order(receipt=receipt, created_by=created_by, client_id=client_id)
    order.full_clean()
    order.save()
    return order, True


@transaction.atomic
def add_order_item(
    *,
    order: Order,
    product: Product,
    quantity: float,
    final_price: Decimal | float | str,
    sold_by: Employee,
    price_override_reason: str | None = None,
    menu_item: MenuItem | None = None,
    client_id: str | None = None,
) -> OrderItem:
    if client_id:
        existing = OrderItem.objects.filter(client_id=client_id).first()
        if existing:
            return existing

    if quantity <= 0:
        raise ValidationError("Quantity must be greater than zero.")

    final_price = Decimal(str(final_price)).quantize(TWO, rounding=ROUND_HALF_UP)
    qty         = Decimal(str(quantity)).quantize(TWO, rounding=ROUND_HALF_UP)

    from .models import PriceListItem

    price_list = _get_or_create_default_price_list()

    try:
        price_list_item = PriceListItem.objects.get(
            price_list=price_list,
            product_id=product.id,
        )
        listed_price = price_list_item.selling_price.quantize(TWO, rounding=ROUND_HALF_UP)
    except PriceListItem.DoesNotExist:
        listed_price = final_price

    price_overridden = final_price != listed_price

    if price_overridden and not price_override_reason:
        raise ValidationError("Price override requires a reason.")

    line_total = (final_price * qty).quantize(TWO, rounding=ROUND_HALF_UP)

    item = OrderItem(
        order=order,
        product_id=product.id,
        product_name=product.name,
        price_list=price_list,
        quantity=qty,
        listed_price=listed_price,
        final_price=final_price,
        price_overridden=price_overridden,
        price_override_reason=price_override_reason or "",
        sold_by=sold_by,
        line_total=line_total,
        menu_item=menu_item,
        client_id=client_id,
    )
    item.full_clean()
    item.save()
    return item


@transaction.atomic
def add_menu_order_item(
    *,
    order: Order,
    menu_item: MenuItem,
    quantity: float,
    sold_by: Employee,
    final_price: Decimal | float | str | None = None,
    price_override_reason: str | None = None,
    client_id: str | None = None,
) -> OrderItem:
    if client_id:
        existing = OrderItem.objects.filter(client_id=client_id).first()
        if existing:
            return existing

    if quantity <= 0:
        raise ValidationError("Quantity must be greater than zero.")

    price_list     = _get_or_create_default_price_list()
    listed_price   = menu_item.price.quantize(TWO, rounding=ROUND_HALF_UP)
    if final_price is None:
        final_price = listed_price
    else:
        final_price = Decimal(str(final_price)).quantize(TWO, rounding=ROUND_HALF_UP)
    qty            = Decimal(str(quantity)).quantize(TWO, rounding=ROUND_HALF_UP)
    line_total     = (final_price * qty).quantize(TWO, rounding=ROUND_HALF_UP)
    product_id     = menu_item.product_id or 0

    price_overridden = final_price != listed_price
    if price_overridden and not price_override_reason:
        raise ValidationError("Price override requires a reason.")

    item = OrderItem(
        order=order,
        product_id=product_id,
        product_name=menu_item.name,
        price_list=price_list,
        quantity=qty,
        listed_price=listed_price,
        final_price=final_price,
        price_overridden=price_overridden,
        price_override_reason=price_override_reason or "",
        sold_by=sold_by,
        line_total=line_total,
        menu_item=menu_item,
        client_id=client_id,
    )
    item.full_clean()
    item.save()
    return item


def _reason_consumption_rows(
    *,
    reason,
    reason_products_map,
    reason_recipes_map,
    ingredients_map,
    menu_item_name: str,
) -> list:
    """
    Build (product, qty_per_sale, note) consumption rows for a manual
    menu item's stock reason, honouring consumption_type:
      DIRECT -> ReasonProduct BOM rows
      RECIPE -> ingredients of linked menu-item recipes
      MIXED  -> both
    """
    ctype = reason.consumption_type
    rows = []
    if ctype in ("DIRECT", "MIXED"):
        rows.extend(
            (rp.product, rp.quantity, f"Reason BOM: {menu_item_name}")
            for rp in reason_products_map.get(reason.id, [])
        )
    if ctype in ("RECIPE", "MIXED"):
        for recipe in reason_recipes_map.get(reason.id, []):
            for ing in ingredients_map.get(recipe.id, []):
                rows.append((
                    ing.product,
                    ing.quantity,
                    f"Reason recipe {recipe.name}: {menu_item_name}",
                ))
    return rows


def _prefetch_cost_maps(all_items):
    """
    Batch-load everything COGS/stock deduction needs for a set of order
    items: products, menu items, stock-reason BOMs/recipes, and recipe
    ingredients. Returns a 5-tuple of lookup maps.
    """
    product_ids   = {i.product_id for i in all_items if i.product_id}
    menu_item_ids = {i.menu_item_id for i in all_items if i.menu_item_id}

    products_map = {
        p.id: p for p in Product.objects.filter(id__in=product_ids)
    }
    menu_items_map = {
        m.id: m
        for m in MenuItem.objects.filter(id__in=menu_item_ids).select_related("stock_reason")
    }

    reason_ids = {
        m.stock_reason_id for m in menu_items_map.values() if m.stock_reason_id
    }
    reason_products_map = defaultdict(list)
    reason_recipes_map = defaultdict(list)
    if reason_ids:
        for rp in (
            ReasonProduct.objects
            .filter(reason_id__in=reason_ids)
            .select_related("product")
        ):
            reason_products_map[rp.reason_id].append(rp)
        # MenuItem.stock_reason is the source of truth for which
        # recipes a reason represents (the legacy linked_menu_items
        # M2M is kept in sync but not read here).
        for mi in MenuItem.objects.filter(
            stock_reason_id__in=reason_ids
        ).only("id", "stock_reason_id", "name"):
            reason_recipes_map[mi.stock_reason_id].append(mi)

    # Ingredients are needed both for recipe menu items on the order
    # and for recipes linked to a stock reason (RECIPE/MIXED
    # consumption), so prefetch both sets.
    ingredient_menu_item_ids = set(menu_item_ids)
    for linked in reason_recipes_map.values():
        ingredient_menu_item_ids.update(mi.id for mi in linked)

    ingredients_map = defaultdict(list)
    if ingredient_menu_item_ids:
        for ing in (
            MenuItemIngredient.objects
            .filter(menu_item_id__in=ingredient_menu_item_ids)
            .select_related("product")
        ):
            ingredients_map[ing.menu_item_id].append(ing)

    return (
        products_map,
        menu_items_map,
        reason_products_map,
        reason_recipes_map,
        ingredients_map,
    )


def _resolve_reason_obj(menu_item, sale_reason):
    """
    Reason stamp: a menu item may override the default SALE reason
    (e.g. COOKING for recipe items). Falls back to SALE when unset,
    inactive, or not valid for stock OUT.
    """
    if menu_item is not None and menu_item.stock_reason_id:
        candidate = menu_item.stock_reason
        if candidate.is_active and candidate.applies_to_out:
            return candidate
    return sale_reason


def _compute_item_cogs(
    item: OrderItem,
    *,
    menu_item,
    ingredients,
    reason_obj,
    reason_products_map,
    reason_recipes_map,
    ingredients_map,
    products_map,
) -> Decimal:
    """
    Cost of one order line at current catalog costs. Shared by
    submit_order (snapshot at sale time) and compute_receipt_cogs
    (historical backfill).
    """
    if ingredients:
        recipe_cost = Decimal("0")
        for ingredient in ingredients:
            if ingredient.product.cost_per_unit is not None:
                recipe_cost += ingredient.quantity * ingredient.product.cost_per_unit
        return (recipe_cost * item.quantity).quantize(TWO, rounding=ROUND_HALF_UP)

    if item.product_id == 0:
        if menu_item is None:
            return Decimal("0.00")
        consumption_rows = _reason_consumption_rows(
            reason=reason_obj,
            reason_products_map=reason_products_map,
            reason_recipes_map=reason_recipes_map,
            ingredients_map=ingredients_map,
            menu_item_name=menu_item.name,
        )
        reason_cost = Decimal("0")
        for product, qty_per_sale, _note in consumption_rows:
            if product.cost_per_unit is not None:
                reason_cost += product.cost_per_unit * qty_per_sale * item.quantity
        return reason_cost.quantize(TWO, rounding=ROUND_HALF_UP)

    product = products_map.get(item.product_id)
    if product is not None and product.cost_per_unit is not None:
        return (product.cost_per_unit * item.quantity).quantize(TWO, rounding=ROUND_HALF_UP)
    return Decimal("0.00")


def compute_receipt_cogs(receipt: Receipt) -> Decimal:
    """
    Recompute a receipt's COGS from current catalog costs without any
    side effects. Used by the backfill_receipt_cogs command for receipts
    submitted before Receipt.cogs existed.
    """
    orders = list(
        Order.objects
        .filter(receipt=receipt)
        .prefetch_related("items")
        .order_by("created_at")
    )
    all_items = [item for order in orders for item in order.items.all()]
    if not all_items:
        return Decimal("0.00")

    (
        products_map,
        menu_items_map,
        reason_products_map,
        reason_recipes_map,
        ingredients_map,
    ) = _prefetch_cost_maps(all_items)

    sale_reason = get_system_reason(StockMovement.SALE)
    total = Decimal("0.00")

    for order in orders:
        for item in order.items.all():
            menu_item = menu_items_map.get(item.menu_item_id)
            ingredients = (
                ingredients_map.get(menu_item.id, [])
                if menu_item is not None else []
            )
            reason_obj = _resolve_reason_obj(menu_item, sale_reason)
            total += _compute_item_cogs(
                item,
                menu_item=menu_item,
                ingredients=ingredients,
                reason_obj=reason_obj,
                reason_products_map=reason_products_map,
                reason_recipes_map=reason_recipes_map,
                ingredients_map=ingredients_map,
                products_map=products_map,
            )

    return total.quantize(TWO, rounding=ROUND_HALF_UP)


# =============================== SUBMIT ORDER ===============================

@transaction.atomic
def submit_order(
    *,
    receipt: Receipt,
    performed_by: Employee,
    emit_stock: bool = True,
) -> Receipt:

    if receipt.status != Receipt.DRAFT:
        raise ValidationError(
            f"Only DRAFT receipts can be submitted. Current status: {receipt.status}"
        )

    all_orders = list(
        Order.objects
        .filter(receipt_id=receipt.pk)
        .prefetch_related("items")
        .order_by("-created_at")
    )

    orders = [o for o in all_orders if o.items.all().count() > 0]

    if not orders:
        raise ValidationError("Receipt has no items.")

    # Prefetch everything the loop needs — without this each item
    # costs a menu_item fetch, an ingredients query, and a
    # Product.objects.get (N+1 per receipt line).
    all_items = [item for order in orders for item in order.items.all()]

    (
        products_map,
        menu_items_map,
        reason_products_map,
        reason_recipes_map,
        ingredients_map,
    ) = _prefetch_cost_maps(all_items)

    remaining_stock = {}
    if emit_stock:
        stock_product_ids = {
            product.id
            for product in products_map.values()
            if product.auto_deduct_on_sale
        }
        for ingredients in ingredients_map.values():
            for ingredient in ingredients:
                stock_product_ids.add(ingredient.product_id)
        for rps in reason_products_map.values():
            for rp in rps:
                stock_product_ids.add(rp.product_id)

        if stock_product_ids:
            stock_rows = (
                StockMovement.objects
                .filter(product_id__in=stock_product_ids)
                .values("product_id")
                .annotate(
                    total_in=Coalesce(
                        Sum("quantity", filter=Q(movement_type=StockMovement.IN)),
                        Decimal("0"),
                        output_field=DecimalField(),
                    ),
                    total_out=Coalesce(
                        Sum("quantity", filter=Q(movement_type=StockMovement.OUT)),
                        Decimal("0"),
                        output_field=DecimalField(),
                    ),
                )
            )
            remaining_stock = {
                row["product_id"]: (row["total_in"] or Decimal("0"))
                - (row["total_out"] or Decimal("0"))
                for row in stock_rows
            }

    subtotal = Decimal("0.00")
    cogs     = Decimal("0.00")
    sale_reason = get_system_reason(StockMovement.SALE)

    for order in orders:
        for item in order.items.all():
            subtotal += (item.final_price * item.quantity).quantize(
                TWO, rounding=ROUND_HALF_UP
            )

            menu_item = menu_items_map.get(item.menu_item_id)
            ingredients = (
                ingredients_map.get(menu_item.id, [])
                if menu_item is not None else []
            )

            # Reason stamp: a menu item may override the default SALE
            # reason (e.g. COOKING for recipe items). Falls back to SALE
            # when unset, inactive, or not valid for stock OUT.
            reason_obj = _resolve_reason_obj(menu_item, sale_reason)

            cogs += _compute_item_cogs(
                item,
                menu_item=menu_item,
                ingredients=ingredients,
                reason_obj=reason_obj,
                reason_products_map=reason_products_map,
                reason_recipes_map=reason_recipes_map,
                ingredients_map=ingredients_map,
                products_map=products_map,
            )

            if ingredients:
                # Recipe item: deduct each ingredient's base-unit quantity.
                for ingredient in ingredients:
                    deducted = False
                    if emit_stock:
                        product_id = ingredient.product_id
                        available = remaining_stock.get(product_id, Decimal("0"))
                        try:
                            with transaction.atomic():
                                movement, _ = remove_stock(
                                    product=ingredient.product,
                                    quantity=ingredient.quantity * item.quantity,
                                    reason=reason_obj,
                                    performed_by=performed_by,
                                    group_id=str(receipt.id),
                                    notes=(
                                        f"Recipe deduction for "
                                        f"{menu_item.name}"
                                    ),
                                    available_stock=available,
                                )
                                remaining_stock[product_id] = (
                                    available - movement.quantity
                                )
                                movement.receipt = receipt
                                movement.order_item_id = item.id
                                movement.save(
                                    update_fields=["receipt", "order_item_id"]
                                )
                                deducted = True
                        except ValidationError as exc:
                            raise ValidationError(str(exc))
                        except Exception as exc:
                            raise ValidationError(
                                f"Unexpected inventory error: {str(exc)}"
                            )
                    POSStockMovement.objects.create(
                        receipt=receipt,
                        product=ingredient.product,
                        quantity=ingredient.quantity * item.quantity,
                        deducted_from_inventory=deducted,
                        notes=f"Recipe: {menu_item.name}",
                        performed_by=performed_by,
                        menu_item=menu_item,
                        order_item=item,
                    )
                continue

            if item.product_id == 0:
                # Manual menu item (no linked product, no recipe):
                # consume whatever the stock reason says leaves the
                # shelf (BOM and/or linked recipes per consumption_type).
                if menu_item is None:
                    continue
                consumption_rows = _reason_consumption_rows(
                    reason=reason_obj,
                    reason_products_map=reason_products_map,
                    reason_recipes_map=reason_recipes_map,
                    ingredients_map=ingredients_map,
                    menu_item_name=menu_item.name,
                )
                if not consumption_rows:
                    continue

                for product, qty_per_sale, note in consumption_rows:
                    deducted = False
                    if emit_stock:
                        product_id = product.id
                        available = remaining_stock.get(product_id, Decimal("0"))
                        try:
                            with transaction.atomic():
                                movement, _ = remove_stock(
                                    product=product,
                                    quantity=qty_per_sale * item.quantity,
                                    reason=reason_obj,
                                    performed_by=performed_by,
                                    group_id=str(receipt.id),
                                    notes=note,
                                    available_stock=available,
                                )
                                remaining_stock[product_id] = (
                                    available - movement.quantity
                                )
                                movement.receipt = receipt
                                movement.order_item_id = item.id
                                movement.save(
                                    update_fields=["receipt", "order_item_id"]
                                )
                                deducted = True
                        except ValidationError as exc:
                            raise ValidationError(str(exc))
                        except Exception as exc:
                            raise ValidationError(
                                f"Unexpected inventory error: {str(exc)}"
                            )
                    POSStockMovement.objects.create(
                        receipt=receipt,
                        product=product,
                        quantity=qty_per_sale * item.quantity,
                        deducted_from_inventory=deducted,
                        notes=note,
                        performed_by=performed_by,
                        menu_item=menu_item,
                        order_item=item,
                    )
                continue

            inventory_deducted = False
            inventory_error    = None
            product            = None

            try:
                product = products_map[item.product_id]
            except KeyError:
                raise ValidationError(
                    f"Product {item.product_id} not found in inventory"
                )

            if emit_stock and product is not None and product.auto_deduct_on_sale:
                product_id = product.id
                available = remaining_stock.get(product_id, Decimal("0"))
                try:
                    with transaction.atomic():
                        movement, _ = remove_stock(
                            product=product,
                            quantity=item.quantity,
                            reason=reason_obj,
                            performed_by=performed_by,
                            group_id=str(receipt.id),
                            available_stock=available,
                        )
                        remaining_stock[product_id] = (
                            available - movement.quantity
                        )
                        movement.receipt = receipt
                        movement.order_item_id = item.id
                        movement.save(update_fields=["receipt", "order_item_id"])
                        inventory_deducted = True
                except ValidationError as exc:
                    raise ValidationError(str(exc))
                except Exception as exc:
                    raise ValidationError(f"Unexpected inventory error: {str(exc)}")

            if product is not None:
                POSStockMovement.objects.create(
                    receipt=receipt,
                    product=product,
                    quantity=item.quantity,
                    deducted_from_inventory=inventory_deducted,
                    notes=inventory_error or "",
                    performed_by=performed_by,
                    menu_item=menu_item,
                    order_item=item,
                )

    subtotal = subtotal.quantize(TWO, rounding=ROUND_HALF_UP)
    cogs     = cogs.quantize(TWO, rounding=ROUND_HALF_UP)

    receipt.subtotal     = subtotal
    receipt.cogs         = cogs
    receipt.total        = (subtotal - receipt.discount).quantize(TWO, rounding=ROUND_HALF_UP)
    receipt.status       = Receipt.PENDING
    receipt.submitted_at = timezone.now()
    receipt.full_clean()
    receipt.save()
    return receipt


# =============================== ATOMIC SUBMIT ===============================

@transaction.atomic
def submit_pos_order(
    *,
    created_by: Employee,
    items: list,
    session: POSSession | None = None,
    receipt: Receipt | None = None,
    discount: Decimal | float | str = 0,
    table_note: str = "",
    client_id: str | None = None,
    order_client_id: str | None = None,
    emit_stock: bool = True,
) -> Receipt:
    """
    Atomic POS submission: creates (or reuses a draft) receipt, one order,
    all order items, then submits — including stock deduction — in a single
    transaction. Replaces the createReceipt → createOrder → addOrderItem×N
    → submitOrder round-trip.

    Pass `receipt` (a DRAFT receipt) to resubmit an edited order; existing
    draft lines are replaced by `items`.
    """
    if client_id:
        existing = Receipt.objects.filter(client_id=client_id).first()
        if existing:
            return existing

    if not items:
        raise ValidationError("Order must contain at least one item.")

    if receipt is None:
        if session is None:
            raise ValidationError("A POS session is required.")
        receipt, _ = create_receipt(
            session=session,
            created_by=created_by,
            discount=discount,
            table_note=table_note,
            client_id=client_id,
        )
    else:
        receipt = Receipt.objects.select_for_update().get(pk=receipt.pk)
        if receipt.status != Receipt.DRAFT:
            raise ValidationError(
                f"Only DRAFT receipts can be submitted. "
                f"Current status: {receipt.status}"
            )
        # Edit mode: replace any previously added draft lines.
        Order.objects.filter(receipt=receipt).delete()
        receipt.discount = Decimal(str(discount)).quantize(TWO, rounding=ROUND_HALF_UP)
        receipt.table_note = table_note
        receipt.save(update_fields=["discount", "table_note", "updated_at"])

    order, _ = create_order(
        receipt=receipt,
        created_by=created_by,
        client_id=order_client_id,
    )

    for entry in items:
        product_id   = entry.get("product_id")
        menu_item_id = entry.get("menu_item_id")
        if bool(product_id) == bool(menu_item_id):
            raise ValidationError(
                "Each order item must specify exactly one of "
                "product_id or menu_item_id."
            )

        if menu_item_id:
            menu_item = _resolve_by_pk_or_client_id(MenuItem, menu_item_id)
            if menu_item is None:
                raise ValidationError(f"Menu item {menu_item_id} not found.")
            add_menu_order_item(
                order=order,
                menu_item=menu_item,
                quantity=entry.get("quantity"),
                sold_by=created_by,
                final_price=entry.get("final_price"),
                price_override_reason=entry.get("price_override_reason"),
                client_id=entry.get("client_id"),
            )
        else:
            if entry.get("final_price") is None:
                raise ValidationError(
                    "final_price is required for product items."
                )
            product = _resolve_by_pk_or_client_id(Product, product_id)
            if product is None:
                raise ValidationError(f"Product {product_id} not found.")
            menu_item = getattr(product, "menu_item", None)
            add_order_item(
                order=order,
                product=product,
                quantity=entry.get("quantity"),
                final_price=entry.get("final_price"),
                price_override_reason=entry.get("price_override_reason"),
                sold_by=created_by,
                menu_item=menu_item,
                client_id=entry.get("client_id"),
            )

    return submit_order(
        receipt=receipt,
        performed_by=created_by,
        emit_stock=emit_stock,
    )


# =============================== RECALL ORDER ===============================

@transaction.atomic
def recall_order(
    *,
    receipt: Receipt,
    recalled_by: Employee,
) -> Receipt:

    if receipt.status != Receipt.PENDING:
        raise ValidationError(
            f"Only PENDING receipts can be recalled. Current status: {receipt.status}"
        )

    stock_movements = POSStockMovement.objects.filter(
        receipt=receipt,
        deducted_from_inventory=True,
    ).select_related("product")

    for movement in stock_movements:
        # Do NOT swallow reversal errors: if stock cannot be restored,
        # the recall must fail and roll back. Otherwise the receipt
        # returns to DRAFT and a resubmit would deduct the same stock
        # a second time.
        with transaction.atomic():
            from inventory.services import add_stock
            add_stock(
                product=movement.product,
                quantity=float(movement.quantity),
                reason=StockMovement.ADJUSTMENT,
                performed_by=recalled_by,
                notes=f"Stock reversal — order recalled: {receipt.receipt_number}",
            )
            movement.deducted_from_inventory = False
            movement.notes = "Reversed on recall"
            movement.save(update_fields=["deducted_from_inventory", "notes"])

    receipt.status       = Receipt.DRAFT
    receipt.submitted_at = None
    receipt.subtotal     = Decimal("0.00")
    receipt.cogs         = Decimal("0.00")
    receipt.total        = Decimal("0.00")
    receipt.save(update_fields=[
        "status", "submitted_at", "subtotal", "cogs", "total", "updated_at",
    ])
    return receipt


# =============================== PAYMENTS ===============================

@transaction.atomic
def accept_payment(
    *,
    receipt_id: int,
    amount: Decimal | float | str,
    method: str,
    received_by: Employee,
    client_id: str | None = None,
) -> Payment:
    if client_id:
        existing = Payment.objects.filter(client_id=client_id).first()
        if existing:
            return existing


    amount = Decimal(str(amount)).quantize(TWO, rounding=ROUND_HALF_UP)
    if amount <= 0:
        raise ValidationError("Payment amount must be greater than zero.")

    receipt = Receipt.objects.select_for_update().get(pk=receipt_id)

    if receipt.status not in {Receipt.PENDING, Receipt.OPEN}:
        raise ValidationError(
            f"Cannot accept payment on a {receipt.status} receipt."
        )

    paid    = receipt.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    balance = (receipt.total - paid).quantize(TWO, rounding=ROUND_HALF_UP)

    if amount > balance:
        raise ValidationError("Payment exceeds remaining balance.")

    payment = Payment(
        receipt=receipt,
        amount=amount,
        method=method,
        received_by=received_by,
        client_id=client_id,
    )
    payment.full_clean()
    payment.save()

    receipt.status = Receipt.PAID if amount == balance else Receipt.OPEN
    receipt.save(update_fields=["status", "updated_at"])
    return payment


# =============================== CREDIT ===============================

@transaction.atomic
def create_credit_account(
    *,
    receipt: Receipt,
    customer_name: str,
    customer_phone: str | None,
    due_date,
    approved_by: Employee,
    client_id: str | None = None,
    return_created: bool = False,
) -> CreditAccount | tuple[CreditAccount, bool]:

    if client_id:
        existing = CreditAccount.objects.filter(client_id=client_id).first()
        if existing:
            return (existing, False) if return_created else existing

    if receipt.status not in {Receipt.PENDING, Receipt.OPEN}:
        raise ValidationError(
            f"Cannot create credit on a {receipt.status} receipt."
        )

    paid = receipt.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    balance = (receipt.total - paid).quantize(TWO, rounding=ROUND_HALF_UP)

    if balance <= 0:
        raise ValidationError("Receipt has no outstanding balance for credit.")

    credit = CreditAccount(
        receipt=receipt,
        customer_name=customer_name,
        customer_phone=customer_phone or "",
        credit_amount=balance,
        due_date=due_date,
        approved_by=approved_by,
        client_id=client_id,
    )
    credit.full_clean()
    credit.save()

    receipt.status = Receipt.CREDIT
    receipt.save(update_fields=["status", "updated_at"])
    return (credit, True) if return_created else credit


# =============================== SETTLE CREDIT ===============================

@transaction.atomic
def settle_credit(
    *,
    credit_id: int,
    amount: Decimal | float | str,
    method: str,
    settled_by: Employee,
    client_id: str | None = None,
    return_created: bool = False,
) -> Payment | tuple[Payment, bool]:

    if client_id:
        existing = Payment.objects.filter(client_id=client_id).first()
        if existing:
            return (existing, False) if return_created else existing

    credit  = get_object_or_404(CreditAccount, pk=credit_id)
    receipt = credit.receipt

    if credit.is_settled:
        raise ValidationError("This credit account is already settled.")

    amount = Decimal(str(amount)).quantize(TWO, rounding=ROUND_HALF_UP)
    if amount <= 0:
        raise ValidationError("Amount must be greater than zero.")

    paid    = receipt.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    balance = (receipt.total - paid).quantize(TWO, rounding=ROUND_HALF_UP)

    if amount > balance:
        raise ValidationError("Amount exceeds outstanding credit balance.")

    payment = Payment(
        receipt=receipt,
        amount=amount,
        method=method,
        received_by=settled_by,
        client_id=client_id,
    )
    payment.full_clean()
    payment.save()

    if amount == balance:
        credit.is_settled = True
        credit.settled_by = settled_by
        credit.settled_at = timezone.now()
        credit.save(update_fields=["is_settled", "settled_by", "settled_at"])
        receipt.status = Receipt.PAID
        receipt.save(update_fields=["status", "updated_at"])

    return (payment, True) if return_created else payment


# =============================== REFUNDS ===============================

@transaction.atomic
def refund_receipt(
    *,
    receipt_id: int,
    reason: str,
    refunded_by: Employee,
    restock_inventory: bool = False,
    refund_method: str | None = None,
    pos_session: POSSession | None = None,
    cash_out_client_id: str | None = None,
) -> Receipt:

    receipt = Receipt.objects.select_for_update().get(pk=receipt_id)

    if receipt.status not in {Receipt.PAID, Receipt.CREDIT}:
        raise ValidationError("Only paid or credit receipts can be refunded.")

    # A refund does not imply that goods are physically returned. Restore only
    # the quantities the POS submission actually deducted, when requested.
    if restock_inventory:
        from inventory.services import add_stock
        for movement in receipt.stock_movements.select_related("product").filter(
            deducted_from_inventory=True
        ):
            add_stock(
                product=movement.product,
                quantity=float(movement.quantity),
                reason=StockMovement.RETURN,
                performed_by=refunded_by,
                funded_by_business=False,
                notes=f"Restocked from refund {receipt.receipt_number}",
            )
            movement.deducted_from_inventory = False
            movement.notes = "Restocked on refund"
            movement.save(update_fields=["deducted_from_inventory", "notes"])

    receipt.status        = Receipt.REFUNDED
    receipt.refund_reason = reason
    receipt.refunded_by   = refunded_by
    receipt.refunded_at   = timezone.now()
    receipt.save()

    if refund_method and refund_method.strip().upper() == CashMovement.CASH:
        paid_total = receipt.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
        if paid_total > 0:
            CashMovement.objects.create(
                client_id=cash_out_client_id,
                pos_session=pos_session or receipt.session,
                recorded_by=refunded_by,
                direction=CashMovement.OUT,
                category=CashMovement.CASH_REFUND,
                amount=paid_total,
                method=CashMovement.CASH,
                notes=f"Refund for {receipt.receipt_number}: {reason}",
                occurred_at=receipt.refunded_at,
                receipt=receipt,
            )

    return receipt


# =============================== MENU ===============================

def create_menu_item(
    *,
    name: str,
    emoji: str,
    price: Decimal | float | str,
    category: str = MenuItem.OTHER,
    is_pinned: bool = False,
    is_available: bool = True,
    client_id: str | None = None,
    product_id: int | None = None,
    stock_reason_id: int | None = None,
) -> MenuItem:
    """
    Creates a MenuItem. If product_id is given, links to that inventory
    product and syncs the price into the default PriceList.
    """
    menu_category = resolve_menu_category(category)

    if product_id:
        try:
            product = InventoryProduct.objects.get(pk=product_id)
            if hasattr(product, "menu_item") and product.menu_item is not None:
                raise ValidationError("This product already has a menu item.")
        except InventoryProduct.DoesNotExist:
            raise ValidationError("Product not found.")
    else:
        product = None

    stock_reason = _resolve_stock_reason(stock_reason_id)

    item = MenuItem(
        name=name,
        emoji=emoji,
        price=Decimal(str(price)).quantize(TWO, rounding=ROUND_HALF_UP),
        category=menu_category.key,
        is_pinned=is_pinned,
        is_available=is_available,
        client_id=client_id,
        product=product,
        stock_reason=stock_reason,
    )
    item.full_clean()
    item.save()

    _sync_price_list_item(item)
    if stock_reason is not None:
        stock_reason.linked_menu_items.add(item)

    return item


def _resolve_stock_reason(stock_reason_id: int | None) -> StockMovementReason | None:
    """Resolve and validate a stock reason for menu-item deduction."""
    if stock_reason_id is None:
        return None
    reason = StockMovementReason.objects.filter(pk=stock_reason_id).first()
    if reason is None:
        raise ValidationError("Stock movement reason not found.")
    if not reason.is_active or not reason.applies_to_out:
        raise ValidationError(
            "Stock reason must be active and apply to stock OUT."
        )
    return reason


def update_menu_item(
    *,
    item_id: int,
    name: str | None = None,
    emoji: str | None = None,
    price: Decimal | float | str | None = None,
    category: str | None = None,
    is_pinned: bool | None = None,
    is_available: bool | None = None,
    stock_reason_id: int | None = None,
    clear_stock_reason: bool = False,
) -> MenuItem:
    """
    Updates a MenuItem. If price changes, syncs the new price into the
    default PriceListItem.
    """
    item = get_object_or_404(MenuItem, pk=item_id)
    old_reason = item.stock_reason

    if category is not None:
        item.category = resolve_menu_category(category).key

    if name         is not None: item.name         = name
    if emoji        is not None: item.emoji        = emoji
    if price        is not None: item.price        = Decimal(str(price)).quantize(TWO, rounding=ROUND_HALF_UP)
    if is_pinned    is not None: item.is_pinned    = is_pinned
    if is_available is not None: item.is_available = is_available

    if clear_stock_reason:
        item.stock_reason = None
    elif stock_reason_id is not None:
        item.stock_reason = _resolve_stock_reason(stock_reason_id)

    item.full_clean()
    item.save()

    _sync_price_list_item(item)

    # Keep the legacy linked_menu_items M2M in sync with the FK.
    if old_reason is not None and old_reason != item.stock_reason:
        old_reason.linked_menu_items.remove(item)
    if item.stock_reason is not None:
        item.stock_reason.linked_menu_items.add(item)

    return item


def delete_menu_item(*, item_id: int) -> bool:
    item = get_object_or_404(MenuItem, pk=item_id)
    if item.product is not None:
        raise ValidationError(
            "Cannot delete an inventory-linked menu item. "
            "Mark it unavailable instead."
        )
    item.delete()
    return True


def get_menu_with_frequency(limit: int = 8) -> list:
    from django.db.models import Count
    items = (
        MenuItem.objects
        .filter(is_available=True, price__gt=Decimal("0.00"))
        .annotate(
            order_count=Count(
                "product__pos_movements__receipt",
                distinct=True,
            )
        )
        .order_by("-is_pinned", "-order_count", "name")
    )
    return list(items)


# =============================== RECIPES ===============================

def set_menu_item_ingredients(
    *,
    menu_item: MenuItem,
    ingredients: list,
) -> list:
    """
    Replace the recipe for a menu item.
    `ingredients` is a list of dicts: {"product_id": int, "quantity": float}.
    Quantities are in each product's BASE unit, per single menu item sale.
    """
    if not ingredients:
        menu_item.ingredients.all().delete()
        return []

    product_ids = [int(i["product_id"]) for i in ingredients]
    products = {
        p.id: p
        for p in Product.objects.filter(pk__in=product_ids)
    }
    missing = set(product_ids) - set(products.keys())
    if missing:
        raise ValidationError(
            f"Products not found: {sorted(missing)}"
        )

    seen = set()
    rows = []
    for entry in ingredients:
        pid = int(entry["product_id"])
        if pid in seen:
            raise ValidationError(
                f"Duplicate ingredient product {pid}"
            )
        seen.add(pid)
        qty = Decimal(str(entry["quantity"]))
        if qty <= 0:
            raise ValidationError(
                f"Ingredient quantity must be greater than zero "
                f"for product {pid}"
            )
        rows.append(
            MenuItemIngredient(
                menu_item=menu_item,
                product=products[pid],
                quantity=qty,
                client_id=entry.get("client_id"),
            )
        )

    with transaction.atomic():
        menu_item.ingredients.all().delete()
        MenuItemIngredient.objects.bulk_create(rows)
        menu_item.updated_at = timezone.now()
        menu_item.save(update_fields=["updated_at"])

    return list(
        menu_item.ingredients.select_related("product").all()
    )


def menu_item_recipe_cost(menu_item: MenuItem) -> Decimal:
    """Total ingredient cost for ONE sale of the menu item."""
    total = Decimal("0")
    for ing in menu_item.ingredients.select_related("product"):
        cost = ing.product.cost_per_unit
        if cost is not None:
            total += ing.quantity * cost
    return total.quantize(TWO, rounding=ROUND_HALF_UP)


# =============================== CASH MOVEMENTS ===============================

@transaction.atomic
def record_cash_movement(
    *,
    recorded_by: Employee,
    direction: str,
    category: str,
    amount: Decimal | float | str,
    method: str = CashMovement.CASH,
    pos_session: POSSession | None = None,
    reference: str | None = None,
    notes: str = "",
    client_id: str | None = None,
    occurred_at=None,
    receipt: Receipt | None = None,
    expense_payment=None,
    salary_payment=None,
) -> tuple[CashMovement, bool]:
    if client_id:
        existing = CashMovement.objects.filter(client_id=client_id).first()
        if existing:
            return existing, False

    direction = (direction or "").strip().upper()
    if direction not in {CashMovement.IN, CashMovement.OUT}:
        raise ValidationError("direction must be IN or OUT.")

    category = (category or "").strip().upper()
    valid_categories = {c[0] for c in CashMovement.CATEGORY_CHOICES}
    if category not in valid_categories:
        raise ValidationError(f"Invalid cash movement category: {category}")

    method = (method or CashMovement.CASH).strip().upper()
    valid_methods = {m[0] for m in CashMovement.METHOD_CHOICES}
    if method not in valid_methods:
        raise ValidationError(f"Invalid cash movement method: {method}")

    amount_dec = Decimal(str(amount)).quantize(TWO, rounding=ROUND_HALF_UP)
    if amount_dec <= 0:
        raise ValidationError("Cash movement amount must be greater than zero.")

    from backend.backdating import validate_business_datetime
    occurred_dt, is_backdated = validate_business_datetime(
        occurred_at,
        field_name="occurred_at",
        user=recorded_by,
        permission_code="pos.backdate",
    )

    movement = CashMovement(
        client_id=client_id,
        pos_session=pos_session,
        recorded_by=recorded_by,
        direction=direction,
        category=category,
        amount=amount_dec,
        method=method,
        reference=(reference or "").strip() or None,
        notes=notes or "",
        occurred_at=occurred_dt or timezone.now(),
        is_backdated=is_backdated,
        receipt=receipt,
        expense_payment=expense_payment,
        salary_payment=salary_payment,
    )
    movement.full_clean()
    movement.save()
    return movement, True
