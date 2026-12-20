# inventory/types.py

from typing import List, Optional
from datetime import datetime

import strawberry
from strawberry.types import Info
from strawberry import Private
from graphql import GraphQLError

from employees.types import EmployeeType


def require_auth(info: Info):
    employee = info.context.user
    if not employee or not employee.is_authenticated:
        raise GraphQLError("Authentication required")
    return employee


# ============================================================
# CATEGORY TYPE
# ============================================================

@strawberry.type
class CategoryType:
    id:   strawberry.ID
    name: str


# ============================================================
# CATEGORY SUGGESTION TYPE
# ============================================================

@strawberry.type
class CategorySuggestionType:
    category:             CategoryType
    matched_product_name: str


# ============================================================
# EXPENSE LINK TYPE
# ============================================================

@strawberry.type
class ExpenseLinkType:
    id:                 strawberry.ID
    item_name:          str
    total_price:        float
    funded_by_business: bool
    created_at:         datetime


# ============================================================
# REASON PRODUCT TYPE (BOM row for a stock movement reason)
# ============================================================

@strawberry.type
class ReasonProductType:
    id:           strawberry.ID
    product_id:   strawberry.ID
    product_name: str
    unit:         str
    quantity:     float


# ============================================================
# STOCK MOVEMENT REASON TYPE
# ============================================================

@strawberry.type
class StockMovementReasonType:
    id: strawberry.ID
    code: str
    name: str
    applies_to_in: bool
    applies_to_out: bool
    requires_expense: bool
    is_sale_related: bool
    requires_verification: bool
    verification_permission: Optional[str]
    category: str
    consumption_type: str
    sort_order: int
    is_system: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime

    @strawberry.field
    async def reason_products(self, info: Info) -> List[ReasonProductType]:
        rows = await info.context.reason_products_by_reason.load(int(self.id))
        return [
            ReasonProductType(
                id=rp.id,
                product_id=rp.product_id,
                product_name=rp.product.name,
                unit=rp.product.unit or "",
                quantity=float(rp.quantity),
            )
            for rp in rows
        ]


# ============================================================
# STOCK MOVEMENT TYPE
# ============================================================

@strawberry.type
class StockMovementType:
    id:            strawberry.ID
    movement_type: str
    reason:        Optional[StockMovementReasonType]
    reason_code:   Optional[str]  # Legacy field for backward compatibility
    quantity:      float
    group_id:      Optional[str]
    notes:         Optional[str]
    created_at:    datetime
    occurred_at:   datetime
    is_backdated:  bool = False

    expense_item_id: Optional[strawberry.ID]
    performed_by:    Optional[EmployeeType]

    _funded_by_business: Private[Optional[bool]]

    @strawberry.field
    def funded_by_business(self) -> Optional[bool]:
        if self.movement_type == "IN":
            return self._funded_by_business
        return None

    @strawberry.field
    async def expense(self, info: Info) -> Optional[ExpenseLinkType]:
        require_auth(info)
        if not self.expense_item_id:
            return None
        expense = await info.context.expense_loader.load(
            int(self.expense_item_id)
        )
        if not expense:
            return None
        return ExpenseLinkType(
            id=expense.id,
            item_name=expense.item_name,
            total_price=float(expense.total_price),
            funded_by_business=self._funded_by_business or False,
            created_at=expense.created_at,
        )


# ============================================================
# PRODUCT PACKAGING TYPE
# ============================================================

@strawberry.type
class ProductPackagingType:
    id:               strawberry.ID
    label:            str
    quantity_in_base: float
    is_purchase_unit: bool
    is_sale_unit:     bool


# ============================================================
# PRODUCT TYPE
# ============================================================

@strawberry.type
class ProductType:
    id:                  strawberry.ID
    name:                str
    unit:                str
    auto_deduct_on_sale: bool
    cost_per_unit:       Optional[float]
    reorder_level:       Optional[float]
    created_at:          datetime

    # category is now a CategoryType object, not a plain string
    category: Optional[CategoryType]

    _current_stock: Private[float]

    @strawberry.field
    def current_stock(self, info: Info) -> float:
        require_auth(info)
        return self._current_stock

    @strawberry.field
    async def movements(self, info: Info) -> List[StockMovementType]:
        require_auth(info)
        return await info.context.movements_by_product_loader.load(
            int(self.id)
        )

    @strawberry.field
    async def packagings(self, info: Info) -> List[ProductPackagingType]:
        require_auth(info)
        packagings = await info.context.packagings_by_product_loader.load(
            int(self.id)
        )
        return [
            ProductPackagingType(
                id=p.id,
                label=p.label,
                quantity_in_base=float(p.quantity_in_base),
                is_purchase_unit=p.is_purchase_unit,
                is_sale_unit=p.is_sale_unit,
            )
            for p in packagings
        ]


# ============================================================
# STOCK RECONCILIATION TYPE
# ============================================================

@strawberry.type
class StockReconciliationType:
    id:               strawberry.ID
    product:          ProductType
    system_quantity:  float
    counted_quantity: float
    difference:       float
    status:           str
    counted_at:       datetime
    counted_by:       Optional[EmployeeType]
    notes:            Optional[str]
    client_id:        Optional[str] = None
    occurred_at:      Optional[datetime] = None
    is_backdated:     bool = False


# ============================================================
# INVENTORY AUDIT VIEW
# ============================================================

@strawberry.type
class InventoryAuditType:
    product:   ProductType
    movements: List[StockMovementType]