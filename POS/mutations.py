# POS Mutations

from typing import List, Optional
from datetime import date, datetime

import strawberry
from strawberry.types import Info
from graphql import GraphQLError
from asgiref.sync import sync_to_async

from employees.decorators import permission_required
from inventory.models import Product, StockMovementReason

from .models import Receipt, Order, POSSession, CreditAccount, MenuItem, CashMovement
from .services import (
    open_pos_session,
    close_pos_session,
    create_receipt          as svc_create_receipt,
    delete_draft_receipt    as svc_delete_draft_receipt,
    create_order            as svc_create_order,
    add_order_item          as svc_add_order_item,
    add_menu_order_item     as svc_add_menu_order_item,
    submit_order            as svc_submit_order,
    submit_pos_order        as svc_submit_pos_order,
    recall_order            as svc_recall_order,
    accept_payment          as svc_accept_payment,
    create_credit_account   as svc_create_credit,
    settle_credit           as svc_settle_credit,
    refund_receipt          as svc_refund_receipt,
    create_menu_category    as svc_create_menu_category,
    create_menu_item        as svc_create_menu_item,
    update_menu_item        as svc_update_menu_item,
    delete_menu_item        as svc_delete_menu_item,
    set_menu_item_ingredients as svc_set_menu_item_ingredients,
    record_cash_movement    as svc_record_cash_movement,
)
from .non_pos import submit_non_pos_sale as svc_submit_non_pos_sale
from .types import (
    POSSessionType,
    ReceiptType,
    OrderType,
    OrderItemType,
    PaymentType,
    CreditAccountType,
    MenuCategoryType,
    MenuItemType,
    MenuItemIngredientType,
    CashMovementType,
    NonPosSaleResultType,
    NonPosInferredItemType,
    NonPosStockUsageType,
)


def _fetch_receipt(pk: int) -> Receipt:
    return (
        Receipt.objects
        .select_related(
            "session",
            "session__employee",
            "created_by",
            "refunded_by",
        )
        .get(pk=pk)
    )


def _non_pos_result(result) -> NonPosSaleResultType:
    inference = result["inference"]
    return NonPosSaleResultType(
        receipt=result["receipt"],
        estimated_revenue=inference["estimated_revenue"],
        estimated_quantity=inference["estimated_quantity"],
        implied_cogs=inference["implied_cogs"],
        variance=inference.get("variance"),
        assumed=inference["assumed"],
        ambiguous=inference["ambiguous"],
        invariant=inference["invariant"],
        uncosted_products=inference["uncosted_products"],
        inferred_items=[
            NonPosInferredItemType(
                menu_item_id=item["menu_item_id"],
                name=item["name"],
                quantity=item["quantity"],
                price=item["price"],
                line_total=item["line_total"],
                assumed=item["assumed"],
            )
            for item in inference["inferred_items"]
        ],
        stock_usage=[
            NonPosStockUsageType(
                product_id=row["product_id"],
                name=row["name"],
                unit=row["unit"],
                quantity=row["quantity"],
                cost_per_unit=row["cost_per_unit"],
                extended_cost=row["extended_cost"],
            )
            for row in inference["usage"]
        ],
        already_existed=result["already_existed"],
    )


# ======================================================
# INPUT TYPES
# ======================================================

@strawberry.input
class OpenSessionInput:
    opening_cash: float = 0.0
    client_id: Optional[str] = None


@strawberry.input
class CloseSessionInput:
    session_id:   strawberry.ID
    closing_cash: float


@strawberry.input
class CreateReceiptInput:
    session_id: strawberry.ID
    discount:   float = 0.0
    table_note: str   = ""
    client_id:  Optional[str] = None


@strawberry.input
class AddOrderItemInput:
    order_id:              strawberry.ID
    product_id:            strawberry.ID
    quantity:              float
    final_price:           float
    price_override_reason: Optional[str] = None
    client_id:             Optional[str] = None


@strawberry.input
class AddMenuOrderItemInput:
    order_id:     strawberry.ID
    menu_item_id: strawberry.ID
    quantity:     float
    client_id:    Optional[str] = None


@strawberry.input
class SubmitPosOrderItemInput:
    quantity:              float
    product_id:            Optional[strawberry.ID] = None
    menu_item_id:          Optional[strawberry.ID] = None
    final_price:           Optional[float] = None
    price_override_reason: Optional[str] = None
    client_id:             Optional[str] = None


@strawberry.input
class SubmitPosOrderInput:
    items:            list[SubmitPosOrderItemInput]
    session_id:       Optional[strawberry.ID] = None
    receipt_id:       Optional[strawberry.ID] = None
    discount:         float = 0.0
    table_note:       str   = ""
    client_id:        Optional[str] = None
    order_client_id:  Optional[str] = None


@strawberry.input
class SubmitNonPosSaleInput:
    session_id:         Optional[strawberry.ID] = None
    total_amount:       float
    stock_reason_id:    Optional[strawberry.ID] = None
    stock_movement_ids: Optional[list[strawberry.ID]] = None
    occurred_after:     Optional[datetime] = None
    occurred_before:    Optional[datetime] = None
    discount:           float = 0.0
    table_note:         str   = ""
    client_id:          Optional[str] = None
    order_client_id:    Optional[str] = None
    allow_variance:     bool  = True


@strawberry.input
class AcceptPaymentInput:
    receipt_id: strawberry.ID
    amount:     float
    method:     str
    client_id:  Optional[str] = None


@strawberry.input
class CreateCreditInput:
    receipt_id:     strawberry.ID
    customer_name:  str
    customer_phone: Optional[str] = None
    due_date:       date
    client_id:      Optional[str] = None


@strawberry.input
class SettleCreditInput:
    credit_id: strawberry.ID
    amount:    float
    method:    str
    client_id: Optional[str] = None


@strawberry.input
class RefundReceiptInput:
    receipt_id: strawberry.ID
    reason:     str
    restock_inventory: bool = False
    refund_method: Optional[str] = None


@strawberry.input
class CashMovementInput:
    direction:      str
    category:       str
    amount:         float
    method:         str = "CASH"
    pos_session_id: Optional[strawberry.ID] = None
    reference:      Optional[str] = None
    notes:          str = ""
    occurred_at:    Optional[datetime] = None
    client_id:      Optional[str] = None


@strawberry.input
class CreateMenuCategoryInput:
    name: str


@strawberry.input
class CreateMenuItemInput:
    name:         str
    emoji:        str
    price:        float
    category:     str  = "other"
    is_pinned:    bool = False
    is_available: bool = True
    client_id:    Optional[str] = None
    product_id:   Optional[strawberry.ID] = None
    stock_reason_id: Optional[strawberry.ID] = None


@strawberry.input
class UpdateMenuItemInput:
    item_id:      strawberry.ID
    name:         Optional[str]   = None
    emoji:        Optional[str]   = None
    price:        Optional[float] = None
    category:     Optional[str]   = None
    is_pinned:    Optional[bool]  = None
    is_available: Optional[bool]  = None
    stock_reason_id: Optional[strawberry.ID] = None
    clear_stock_reason: bool = False


@strawberry.input
class RecipeIngredientInput:
    product_id: strawberry.ID
    quantity:   float
    client_id:  Optional[str] = None


@strawberry.input
class SetMenuItemIngredientsInput:
    item_id:      strawberry.ID
    ingredients:  list[RecipeIngredientInput]


# ======================================================
# MUTATIONS
# ======================================================

@strawberry.type
class POSMutation:

    # ── SESSION ──────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.open_session")
    async def open_pos_session(
        self, info: Info, input: OpenSessionInput
    ) -> POSSessionType:
        user = info.context.user
        try:
            return await sync_to_async(open_pos_session)(
                employee=user,
                opening_cash=input.opening_cash,
                client_id=input.client_id,
            )
        except Exception as e:
            raise GraphQLError(str(e))

    @strawberry.mutation
    @permission_required("pos.close_session")
    async def close_pos_session(
        self, info: Info, input: CloseSessionInput
    ) -> POSSessionType:
        try:
            return await sync_to_async(close_pos_session)(
                session_id=int(input.session_id),
                closing_cash=input.closing_cash,
            )
        except Exception as e:
            raise GraphQLError(str(e))

    # ── RECEIPT ──────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.create_order")
    async def create_receipt(
        self, info: Info, input: CreateReceiptInput
    ) -> ReceiptType:
        user = info.context.user
        try:
            session = await sync_to_async(
                POSSession.objects.select_related("employee").get
            )(pk=int(input.session_id), is_active=True)
            receipt, _ = await sync_to_async(svc_create_receipt)(
                session=session,
                created_by=user,
                discount=input.discount,
                table_note=input.table_note,
                client_id=input.client_id,
            )
            return await sync_to_async(_fetch_receipt)(receipt.id)
        except POSSession.DoesNotExist:
            raise GraphQLError("Active session not found.")
        except Exception as e:
            raise GraphQLError(str(e))

    # ── ORDER ────────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.create_order")
    async def delete_draft_receipt(
        self, info: Info, receipt_id: strawberry.ID
    ) -> bool:
        user = info.context.user
        try:
            return await sync_to_async(svc_delete_draft_receipt)(
                receipt_id=int(receipt_id),
                deleted_by=user,
            )
        except Receipt.DoesNotExist:
            raise GraphQLError("Receipt not found.")
        except Exception as e:
            raise GraphQLError(str(e))

    @strawberry.mutation
    @permission_required("pos.create_order")
    async def create_order(
        self, info: Info, receipt_id: strawberry.ID
    ) -> OrderType:
        user = info.context.user
        try:
            receipt = await sync_to_async(_fetch_receipt)(int(receipt_id))
            order, _ = await sync_to_async(svc_create_order)(
                receipt=receipt,
                created_by=user,
            )
            return order
        except Receipt.DoesNotExist:
            raise GraphQLError("Receipt not found.")
        except Exception as e:
            raise GraphQLError(str(e))

    @strawberry.mutation
    @permission_required("pos.create_order")
    async def add_order_item(
        self, info: Info, input: AddOrderItemInput
    ) -> OrderItemType:
        user = info.context.user
        try:
            order   = await sync_to_async(
                Order.objects.select_related("receipt", "created_by").get
            )(pk=int(input.order_id))
            product = await sync_to_async(Product.objects.get)(pk=int(input.product_id))

            menu_item = await sync_to_async(
                lambda: getattr(product, "menu_item", None)
            )()

            return await sync_to_async(svc_add_order_item)(
                order=order,
                product=product,
                quantity=input.quantity,
                final_price=input.final_price,
                price_override_reason=input.price_override_reason,
                sold_by=user,
                menu_item=menu_item,
                client_id=input.client_id,
            )
        except Order.DoesNotExist:
            raise GraphQLError("Order not found.")
        except Product.DoesNotExist:
            raise GraphQLError("Product not found.")
        except Exception as e:
            raise GraphQLError(str(e))

    @strawberry.mutation
    @permission_required("pos.create_order")
    async def add_menu_order_item(
        self, info: Info, input: AddMenuOrderItemInput
    ) -> OrderItemType:
        user = info.context.user
        try:
            order     = await sync_to_async(
                Order.objects.select_related("receipt", "created_by").get
            )(pk=int(input.order_id))
            menu_item = await sync_to_async(MenuItem.objects.get)(pk=int(input.menu_item_id))
            return await sync_to_async(svc_add_menu_order_item)(
                order=order,
                menu_item=menu_item,
                quantity=input.quantity,
                sold_by=user,
                client_id=input.client_id,
            )
        except Order.DoesNotExist:
            raise GraphQLError("Order not found.")
        except MenuItem.DoesNotExist:
            raise GraphQLError("Menu item not found.")
        except Exception as e:
            raise GraphQLError(str(e))

    # ── SUBMIT ───────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.create_order")
    async def submit_order(
        self, info: Info, receipt_id: strawberry.ID
    ) -> ReceiptType:
        user = info.context.user
        try:
            receipt = await sync_to_async(_fetch_receipt)(int(receipt_id))
            result  = await sync_to_async(svc_submit_order)(
                receipt=receipt,
                performed_by=user,
            )
            return await sync_to_async(_fetch_receipt)(result.id)
        except Receipt.DoesNotExist:
            raise GraphQLError("Receipt not found.")
        except Exception as e:
            raise GraphQLError(str(e))

    # ── ATOMIC SUBMIT ────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.create_order")
    async def submit_pos_order(
        self, info: Info, input: SubmitPosOrderInput
    ) -> ReceiptType:
        user = info.context.user
        try:
            session = None
            receipt = None
            if input.receipt_id is not None:
                receipt = await sync_to_async(_fetch_receipt)(int(input.receipt_id))
            elif input.session_id is not None:
                session = await sync_to_async(
                    POSSession.objects.select_related("employee").get
                )(pk=int(input.session_id), is_active=True)
            else:
                raise GraphQLError("Either session_id or receipt_id is required.")

            result = await sync_to_async(svc_submit_pos_order)(
                session=session,
                receipt=receipt,
                created_by=user,
                items=[
                    {
                        "product_id":           i.product_id,
                        "menu_item_id":         i.menu_item_id,
                        "quantity":             i.quantity,
                        "final_price":          i.final_price,
                        "price_override_reason": i.price_override_reason,
                        "client_id":            i.client_id,
                    }
                    for i in input.items
                ],
                discount=input.discount,
                table_note=input.table_note,
                client_id=input.client_id,
                order_client_id=input.order_client_id,
            )
            return await sync_to_async(_fetch_receipt)(result.id)
        except POSSession.DoesNotExist:
            raise GraphQLError("Active session not found.")
        except Receipt.DoesNotExist:
            raise GraphQLError("Receipt not found.")
        except GraphQLError:
            raise
        except Exception as e:
            raise GraphQLError(str(e))

    # ── NON-POS SALE ─────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.non_pos_sale")
    async def submit_non_pos_sale(
        self, info: Info, input: SubmitNonPosSaleInput
    ) -> NonPosSaleResultType:
        user = info.context.user
        try:
            if input.session_id is None:
                raise GraphQLError("session_id is required.")
            session = await sync_to_async(
                POSSession.objects.select_related("employee").get
            )(pk=int(input.session_id), is_active=True)

            stock_reason = None
            if input.stock_reason_id is not None:
                stock_reason = await sync_to_async(
                    StockMovementReason.objects.get
                )(pk=int(input.stock_reason_id))

            result = await sync_to_async(svc_submit_non_pos_sale)(
                session=session,
                created_by=user,
                total_amount=input.total_amount,
                stock_reason=stock_reason,
                stock_movement_ids=(
                    [int(mid) for mid in input.stock_movement_ids]
                    if input.stock_movement_ids else None
                ),
                occurred_after=input.occurred_after,
                occurred_before=input.occurred_before,
                discount=input.discount,
                table_note=input.table_note,
                client_id=input.client_id,
                order_client_id=input.order_client_id,
                allow_variance=input.allow_variance,
            )
            return _non_pos_result(result)
        except POSSession.DoesNotExist:
            raise GraphQLError("Active session not found.")
        except StockMovementReason.DoesNotExist:
            raise GraphQLError("Stock reason not found.")
        except GraphQLError:
            raise
        except Exception as e:
            raise GraphQLError(str(e))

    # ── RECALL ───────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.recall_order")
    async def recall_order(
        self, info: Info, receipt_id: strawberry.ID
    ) -> ReceiptType:
        user = info.context.user
        try:
            receipt    = await sync_to_async(_fetch_receipt)(int(receipt_id))
            creator_id = await sync_to_async(lambda: receipt.created_by_id)()
            if creator_id != user.id:
                raise GraphQLError("You can only recall your own orders.")
            result = await sync_to_async(svc_recall_order)(
                receipt=receipt,
                recalled_by=user,
            )
            return await sync_to_async(_fetch_receipt)(result.id)
        except Receipt.DoesNotExist:
            raise GraphQLError("Receipt not found.")
        except GraphQLError:
            raise
        except Exception as e:
            raise GraphQLError(str(e))

    # ── PAYMENT ──────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.accept_payment")
    async def accept_payment(
        self, info: Info, input: AcceptPaymentInput
    ) -> PaymentType:
        user = info.context.user
        try:
            return await sync_to_async(svc_accept_payment)(
                receipt_id=int(input.receipt_id),
                amount=input.amount,
                method=input.method,
                received_by=user,
                client_id=input.client_id,
            )
        except Exception as e:
            raise GraphQLError(str(e))

    # ── CREDIT ───────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.create_credit")
    async def create_credit(
        self, info: Info, input: CreateCreditInput
    ) -> CreditAccountType:
        user = info.context.user
        try:
            receipt = await sync_to_async(_fetch_receipt)(int(input.receipt_id))
            return await sync_to_async(svc_create_credit)(
                receipt=receipt,
                customer_name=input.customer_name,
                customer_phone=input.customer_phone,
                due_date=input.due_date,
                approved_by=user,
                client_id=input.client_id,
            )
        except Receipt.DoesNotExist:
            raise GraphQLError("Receipt not found.")
        except Exception as e:
            raise GraphQLError(str(e))

    # ── SETTLE CREDIT ─────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.settle_credit")
    async def settle_credit(
        self, info: Info, input: SettleCreditInput
    ) -> PaymentType:
        user = info.context.user
        try:
            return await sync_to_async(svc_settle_credit)(
                credit_id=int(input.credit_id),
                amount=input.amount,
                method=input.method,
                settled_by=user,
                client_id=input.client_id,
            )
        except Exception as e:
            raise GraphQLError(str(e))

    # ── REFUND ───────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.refund_order")
    async def refund_receipt(
        self, info: Info, input: RefundReceiptInput
    ) -> ReceiptType:
        user = info.context.user
        try:
            result = await sync_to_async(svc_refund_receipt)(
                receipt_id=int(input.receipt_id),
                reason=input.reason,
                refunded_by=user,
                restock_inventory=input.restock_inventory,
                refund_method=input.refund_method,
            )
            return await sync_to_async(_fetch_receipt)(result.id)
        except Exception as e:
            raise GraphQLError(str(e))

    # ── MENU ─────────────────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.manage_menu")
    async def create_menu_category(
        self, info: Info, input: CreateMenuCategoryInput
    ) -> MenuCategoryType:
        try:
            category = await sync_to_async(svc_create_menu_category)(name=input.name)
            return MenuCategoryType(
                key=category.key,
                label=category.label,
                count=0,
            )
        except Exception as e:
            raise GraphQLError(str(e))

    @strawberry.mutation
    @permission_required("pos.manage_menu")
    async def create_menu_item(
        self, info: Info, input: CreateMenuItemInput
    ) -> MenuItemType:
        try:
            return await sync_to_async(svc_create_menu_item)(
                name=input.name,
                emoji=input.emoji,
                price=input.price,
                category=input.category,
                is_pinned=input.is_pinned,
                is_available=input.is_available,
                client_id=input.client_id,
                product_id=int(input.product_id) if input.product_id else None,
                stock_reason_id=int(input.stock_reason_id) if input.stock_reason_id else None,
            )
        except Exception as e:
            raise GraphQLError(str(e))

    @strawberry.mutation
    @permission_required("pos.manage_menu")
    async def update_menu_item(
        self, info: Info, input: UpdateMenuItemInput
    ) -> MenuItemType:
        try:
            return await sync_to_async(svc_update_menu_item)(
                item_id=int(input.item_id),
                name=input.name,
                emoji=input.emoji,
                price=float(input.price) if input.price is not None else None,
                category=input.category,
                is_pinned=input.is_pinned,
                is_available=input.is_available,
                stock_reason_id=int(input.stock_reason_id) if input.stock_reason_id else None,
                clear_stock_reason=input.clear_stock_reason,
            )
        except Exception as e:
            raise GraphQLError(str(e))

    @strawberry.mutation
    @permission_required("pos.manage_menu")
    async def delete_menu_item(
        self, info: Info, item_id: strawberry.ID
    ) -> bool:
        try:
            return await sync_to_async(svc_delete_menu_item)(item_id=int(item_id))
        except Exception as e:
            raise GraphQLError(str(e))

    @strawberry.mutation
    @permission_required("pos.manage_menu")
    async def set_menu_item_ingredients(
        self, info: Info, input: SetMenuItemIngredientsInput
    ) -> List[MenuItemIngredientType]:
        try:
            menu_item = await sync_to_async(MenuItem.objects.get)(
                pk=int(input.item_id)
            )
            rows = await sync_to_async(svc_set_menu_item_ingredients)(
                menu_item=menu_item,
                ingredients=[
                    {
                        "product_id": int(i.product_id),
                        "quantity": i.quantity,
                        "client_id": i.client_id,
                    }
                    for i in input.ingredients
                ],
            )
            return [
                MenuItemIngredientType(
                    id=ing.id,
                    product_id=ing.product_id,
                    product_name=ing.product.name,
                    unit=ing.product.unit or "",
                    quantity=ing.quantity,
                    client_id=str(ing.client_id) if ing.client_id else None,
                )
                for ing in rows
            ]
        except MenuItem.DoesNotExist:
            raise GraphQLError("Menu item not found.")
        except Exception as e:
            raise GraphQLError(str(e))

    # ── CASH MOVEMENTS ───────────────────────────────────

    @strawberry.mutation
    @permission_required("pos.cash_movement")
    async def record_cash_movement(
        self, info: Info, input: CashMovementInput
    ) -> CashMovementType:
        user = info.context.user
        try:
            def run():
                pos_session = None
                if input.pos_session_id is not None:
                    pos_session = POSSession.objects.filter(pk=int(input.pos_session_id)).first()
                    if not pos_session:
                        raise GraphQLError(f"POS session {input.pos_session_id} not found.")
                movement, _ = svc_record_cash_movement(
                    recorded_by=user,
                    direction=input.direction,
                    category=input.category,
                    amount=input.amount,
                    method=input.method,
                    pos_session=pos_session,
                    reference=input.reference,
                    notes=input.notes,
                    occurred_at=input.occurred_at,
                    client_id=input.client_id,
                )
                return movement

            return await sync_to_async(run)()
        except GraphQLError:
            raise
        except Exception as e:
            raise GraphQLError(str(e))
