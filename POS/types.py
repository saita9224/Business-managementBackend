# POS/types.py

from typing import List, Optional
from datetime import datetime, date
from decimal import Decimal

import strawberry
from strawberry.types import Info
from asgiref.sync import sync_to_async

from employees.types import EmployeeType
from inventory.types import StockMovementReasonType

from .models import (
    POSSession,
    Receipt,
    Order,
    OrderItem,
    Payment,
    CreditAccount,
    POSStockMovement,
    MenuItem,
    MenuItemIngredient,
)


@strawberry.type
class UnpricedProductType:
    product_id:   strawberry.ID
    product_name: str
    unit:         str


@strawberry.type
class MenuCategoryType:
    """
    A business-defined menu category.
    count reflects available, priced items in that category — used by
    the Menu Manager category picker and by the waiter POS category pills.
    """
    key:   str
    label: str
    count: int


@strawberry.type
class MenuItemIngredientType:
    id:          strawberry.ID
    product_id:  strawberry.ID
    product_name: str
    unit:        str
    quantity:    Decimal
    client_id:   Optional[str] = None


@strawberry.type
class MenuItemType:
    id:           strawberry.ID
    name:         str
    emoji:        str
    price:        Decimal
    is_available: bool
    is_pinned:    bool
    category:     str
    product_id:   Optional[strawberry.ID]
    stock_reason_id: Optional[strawberry.ID]

    @strawberry.field
    def client_id(self) -> Optional[str]:
        value = getattr(self, "client_id", None)
        return str(value) if value else None

    @strawberry.field
    def has_inventory(self) -> bool:
        return self.product_id is not None

    @strawberry.field
    async def stock_reason(self, info: Info) -> Optional[StockMovementReasonType]:
        if not self.stock_reason_id:
            return None
        return await sync_to_async(lambda: self.stock_reason)()

    @strawberry.field
    async def is_recipe(self, info: Info) -> bool:
        ingredients = await info.context.ingredients_by_menu_item.load(int(self.id))
        return len(ingredients) > 0

    @strawberry.field
    async def ingredients(self, info: Info) -> List[MenuItemIngredientType]:
        rows = await info.context.ingredients_by_menu_item.load(int(self.id))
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

    @strawberry.field
    async def recipe_cost(self, info: Info) -> Optional[Decimal]:
        rows = await info.context.ingredients_by_menu_item.load(int(self.id))
        if not rows:
            return None
        total = Decimal("0")
        for ing in rows:
            cost = ing.product.cost_per_unit
            if cost is not None:
                total += ing.quantity * cost
        return total


@strawberry.type
class POSSessionType:
    id: strawberry.ID
    opened_at: datetime
    closed_at: Optional[datetime]
    opening_cash: Decimal
    closing_cash: Optional[Decimal]
    is_active: bool

    @strawberry.field
    def client_id(self) -> Optional[str]:
        value = getattr(self, "client_id", None)
        return str(value) if value else None

    @strawberry.field
    async def employee(self, info: Info) -> EmployeeType:
        return await sync_to_async(lambda: self.employee)()

    @strawberry.field
    async def receipts(self, info: Info) -> List["ReceiptType"]:
        return await info.context.receipts_by_session.load(int(self.id))


@strawberry.type
class ReceiptType:
    id: strawberry.ID
    receipt_number: str
    subtotal: Decimal
    discount: Decimal
    total: Decimal
    cogs: Decimal
    status: str
    table_note: str
    created_at: datetime
    submitted_at: Optional[datetime]

    @strawberry.field
    def client_id(self) -> Optional[str]:
        value = getattr(self, "client_id", None)
        return str(value) if value else None

    @strawberry.field
    async def created_by(self, info: Info) -> EmployeeType:
        return await sync_to_async(lambda: self.created_by)()

    @strawberry.field
    async def session(self, info: Info) -> POSSessionType:
        return await sync_to_async(lambda: self.session)()

    @strawberry.field
    async def orders(self, info: Info) -> List["OrderType"]:
        return await info.context.orders_by_receipt.load(int(self.id))

    @strawberry.field
    async def payments(self, info: Info) -> List["PaymentType"]:
        return await info.context.payments_by_receipt.load(int(self.id))

    @strawberry.field
    async def credit(self, info: Info) -> Optional["CreditAccountType"]:
        return await info.context.credit_by_receipt.load(int(self.id))

    @strawberry.field
    async def stock_movements(self, info: Info) -> List["POSStockMovementType"]:
        return await info.context.stock_by_receipt.load(int(self.id))

    @strawberry.field
    async def balance(self, info: Info) -> Decimal:
        payments = await info.context.payments_by_receipt.load(int(self.id))
        paid = sum(p.amount for p in payments)
        return self.total - paid


@strawberry.type
class OrderType:
    id: strawberry.ID
    is_saved: bool
    is_refunded: bool
    created_at: datetime

    @strawberry.field
    def client_id(self) -> Optional[str]:
        value = getattr(self, "client_id", None)
        return str(value) if value else None

    @strawberry.field
    async def created_by(self, info: Info) -> EmployeeType:
        return await sync_to_async(lambda: self.created_by)()

    @strawberry.field
    async def items(self, info: Info) -> List["OrderItemType"]:
        return await info.context.items_by_order.load(int(self.id))


@strawberry.type
class OrderItemType:
    id: strawberry.ID
    product_id: strawberry.ID
    product_name: str
    quantity: Decimal
    listed_price: Decimal
    final_price: Decimal
    price_overridden: bool
    price_override_reason: Optional[str]
    line_total: Decimal
    menu_item_id: Optional[strawberry.ID]

    @strawberry.field
    def client_id(self) -> Optional[str]:
        value = getattr(self, "client_id", None)
        return str(value) if value else None

    @strawberry.field
    async def price_override_by(self, info: Info) -> Optional[EmployeeType]:
        return await sync_to_async(lambda: self.price_override_by)()

    @strawberry.field
    def effective_price(self) -> Decimal:
        return self.final_price


@strawberry.type
class PaymentType:
    id: strawberry.ID
    method: str
    amount: Decimal
    created_at: datetime

    @strawberry.field
    def client_id(self) -> Optional[str]:
        value = getattr(self, "client_id", None)
        return str(value) if value else None

    @strawberry.field
    async def received_by(self, info: Info) -> EmployeeType:
        return await sync_to_async(lambda: self.received_by)()


@strawberry.type
class CreditAccountType:
    id: strawberry.ID
    customer_name: str
    customer_phone: Optional[str]
    credit_amount: Decimal
    due_date: date
    is_settled: bool
    settled_at: Optional[datetime]

    @strawberry.field
    def client_id(self) -> Optional[str]:
        value = getattr(self, "client_id", None)
        return str(value) if value else None

    @strawberry.field
    async def approved_by(self, info: Info) -> EmployeeType:
        return await sync_to_async(lambda: self.approved_by)()

    @strawberry.field
    async def settled_by(self, info: Info) -> Optional[EmployeeType]:
        return await sync_to_async(lambda: self.settled_by)()


@strawberry.type
class POSStockMovementType:
    id: strawberry.ID
    product_id: strawberry.ID
    quantity: Decimal
    deducted_from_inventory: bool
    notes: Optional[str]
    created_at: datetime
    menu_item_id: Optional[strawberry.ID]
    order_item_id: Optional[strawberry.ID]

    @strawberry.field
    async def menu_item(self, info: Info) -> Optional[MenuItemType]:
        if not self.menu_item_id:
            return None
        return await sync_to_async(lambda: self.menu_item)()

    @strawberry.field
    async def order_item(self, info: Info) -> Optional[OrderItemType]:
        if not self.order_item_id:
            return None
        return await sync_to_async(lambda: self.order_item)()


@strawberry.type
class CashMovementType:
    id: strawberry.ID
    direction: str
    category: str
    amount: Decimal
    method: str
    reference: Optional[str]
    notes: str
    occurred_at: datetime
    created_at: datetime
    is_backdated: bool = False
    pos_session_id: Optional[strawberry.ID]
    recorded_by_id: Optional[strawberry.ID]
    receipt_id: Optional[strawberry.ID]
    expense_payment_id: Optional[strawberry.ID]
    salary_payment_id: Optional[strawberry.ID]

    @strawberry.field
    def client_id(self) -> Optional[str]:
        value = getattr(self, "client_id", None)
        return str(value) if value else None

    @strawberry.field
    async def recorded_by(self, info: Info) -> Optional[EmployeeType]:
        if not self.recorded_by_id:
            return None
        return await sync_to_async(lambda: self.recorded_by)()


@strawberry.type
class NonPosInferredItemType:
    menu_item_id: strawberry.ID
    name: str
    quantity: Decimal
    price: Decimal
    line_total: Decimal
    assumed: bool


@strawberry.type
class NonPosStockUsageType:
    product_id: strawberry.ID
    name: str
    unit: str
    quantity: Decimal
    cost_per_unit: Optional[Decimal]
    extended_cost: Decimal


@strawberry.type
class NonPosSaleResultType:
    receipt: ReceiptType
    estimated_revenue: Decimal
    estimated_quantity: Decimal
    implied_cogs: Decimal
    variance: Optional[Decimal]
    assumed: bool
    ambiguous: bool
    invariant: bool
    uncosted_products: List[str]
    inferred_items: List[NonPosInferredItemType]
    stock_usage: List[NonPosStockUsageType]
    already_existed: bool
