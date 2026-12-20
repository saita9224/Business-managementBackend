# inventory/mutations.py

import re
from decimal import Decimal
from datetime import datetime
from typing import Optional, List

import strawberry
from strawberry.types import Info
from graphql import GraphQLError
from asgiref.sync import sync_to_async

from employees.decorators import permission_required

from .models import (
    Product,
    StockReconciliation,
    Category,
    StockMovementReason,
    ReasonProduct,
)
from .queries import wrap_product
from .services import (
    add_stock                  as add_stock_service,
    add_stock_from_expense     as add_stock_from_expense_service,
    remove_stock               as remove_stock_service,
    create_product             as create_product_service,
    create_product_with_stock  as create_product_with_stock_service,
    update_product_cost        as update_product_cost_service,
    create_product_packaging   as create_product_packaging_service,
    delete_product_packaging   as delete_product_packaging_service,
    submit_reconciliation      as submit_reconciliation_service,
    approve_reconciliation     as approve_reconciliation_service,
    reject_reconciliation      as reject_reconciliation_service,
)
from .types import (
    ProductType,
    ProductPackagingType,
    CategoryType,
    StockMovementType,
    StockMovementReasonType,
    StockReconciliationType,
)


# ============================================================
# INPUT TYPES
# ============================================================

def _ensure_verification_permission(code: str) -> str:
    """
    Normalize a reason's verification_permission code and make sure a
    Permission row exists for it, so the code appears in the
    permissions list and can be assigned to roles.
    """
    from employees.models import Permission

    code = (code or "").strip()
    if not code:
        raise ValueError("Verification permission code is required")
    if not re.fullmatch(r"[A-Za-z0-9_.]+", code):
        raise ValueError(f"Invalid permission code: '{code}'")

    Permission.objects.get_or_create(
        code=code,
        defaults={
            "name": code,
            "description": "Auto-created from a stock movement reason",
        },
    )
    return code


@strawberry.input
class CreateCategoryInput:
    name: str


@strawberry.input
class CreateProductInput:
    name:                str
    unit:                str
    category_id:         Optional[strawberry.ID] = None
    auto_deduct_on_sale: bool = False
    reorder_level:       Optional[float] = None
    cost_per_unit:       Optional[float] = None
    cost_packaging:      Optional[str] = None


@strawberry.input
class CreateProductWithStockInput:
    name:                str
    unit:                str
    category_id:         Optional[strawberry.ID] = None
    quantity:            float
    expense_item_id:     strawberry.ID
    auto_deduct_on_sale: bool = False
    packaging:           Optional[str] = None
    reorder_level:       Optional[float] = None


@strawberry.input
class UpdateProductReorderLevelInput:
    product_id:    strawberry.ID
    reorder_level: Optional[float] = None


@strawberry.input
class UpdateProductCostInput:
    product_id:     strawberry.ID
    cost_per_unit:  Optional[float] = None
    cost_packaging: Optional[str] = None


@strawberry.input
class AddStockFromExpenseInput:
    product_id:      strawberry.ID
    quantity:        float
    expense_item_id: strawberry.ID
    packaging:       Optional[str] = None


@strawberry.input
class AddStockInput:
    product_id:         strawberry.ID
    quantity:           float
    reason:             str
    funded_by_business: bool
    notes:              Optional[str] = None
    expense_item_id:    Optional[strawberry.ID] = None
    group_id:           Optional[str] = None
    client_id:          Optional[str] = None
    packaging:          Optional[str] = None
    balance_return_for_reason_id: Optional[strawberry.ID] = None
    occurred_at:        Optional[datetime] = None


@strawberry.input
class RemoveStockInput:
    product_id: strawberry.ID
    quantity:   float
    reason:     str
    notes:      Optional[str] = None
    client_id:  Optional[str] = None
    packaging:  Optional[str] = None
    occurred_at: Optional[datetime] = None


@strawberry.input
class CreateProductPackagingInput:
    product_id:        strawberry.ID
    label:             str
    quantity_in_base:  float
    is_purchase_unit:  bool = False
    is_sale_unit:      bool = False
    client_id:         Optional[str] = None


@strawberry.input
class StockCountEntryInput:
    product_id:       strawberry.ID
    counted_quantity: float
    client_id:        Optional[str] = None


@strawberry.input
class SubmitReconciliationInput:
    counts:      List[StockCountEntryInput]
    occurred_at: Optional[datetime] = None


# ============================================================
# STOCK MOVEMENT REASON INPUT TYPES
# ============================================================

@strawberry.input
class ReasonProductInput:
    product_id: strawberry.ID
    quantity:   float


@strawberry.input
class CreateStockMovementReasonInput:
    code: str
    name: str
    applies_to_in: bool = False
    applies_to_out: bool = False
    requires_expense: bool = False
    is_sale_related: bool = False
    requires_verification: bool = False
    verification_permission: Optional[str] = None
    category: str = "OTHER"
    consumption_type: str = "MIXED"
    sort_order: int = 0
    linked_menu_item_ids: Optional[List[strawberry.ID]] = None
    linked_product_ids: Optional[List[strawberry.ID]] = None
    reason_products: Optional[List[ReasonProductInput]] = None


@strawberry.input
class UpdateStockMovementReasonInput:
    reason_id: strawberry.ID
    name: Optional[str] = None
    applies_to_in: Optional[bool] = None
    applies_to_out: Optional[bool] = None
    requires_expense: Optional[bool] = None
    is_sale_related: Optional[bool] = None
    requires_verification: Optional[bool] = None
    verification_permission: Optional[str] = None
    category: Optional[str] = None
    consumption_type: Optional[str] = None
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None
    linked_menu_item_ids: Optional[List[strawberry.ID]] = None
    linked_product_ids: Optional[List[strawberry.ID]] = None
    reason_products: Optional[List[ReasonProductInput]] = None


def _sync_reason_products(reason, reason_products, linked_product_ids):
    """
    Replace the reason's BOM rows (ReasonProduct).
    `reason_products` entries carry explicit quantities; legacy
    `linked_product_ids` map to quantity=1. No-op when both are None.
    """
    if reason_products is None and linked_product_ids is None:
        return

    rows = []
    seen = set()
    if reason_products is not None:
        for entry in reason_products:
            pid = int(entry.product_id)
            if pid in seen:
                raise ValueError(f"Duplicate product {pid} in reason products")
            seen.add(pid)
            qty = Decimal(str(entry.quantity))
            if qty <= 0:
                raise ValueError(
                    "Reason product quantity must be greater than zero"
                )
            rows.append(
                ReasonProduct(reason=reason, product_id=pid, quantity=qty)
            )
    elif linked_product_ids is not None:
        for pid in linked_product_ids:
            pid = int(pid)
            if pid in seen:
                continue
            seen.add(pid)
            rows.append(
                ReasonProduct(reason=reason, product_id=pid, quantity=Decimal("1"))
            )

    if seen:
        existing = set(
            Product.objects.filter(pk__in=seen).values_list("pk", flat=True)
        )
        missing = seen - existing
        if missing:
            raise ValueError(f"Products not found: {sorted(missing)}")

    reason.reason_products.all().delete()
    ReasonProduct.objects.bulk_create(rows)


def _sync_menu_item_links(reason, menu_item_ids):
    """
    Keep MenuItem.stock_reason in sync with the legacy
    linked_menu_items M2M when a reason mutation provides the list.
    """
    from POS.models import MenuItem

    ids = [int(mid) for mid in menu_item_ids]
    MenuItem.objects.filter(pk__in=ids).update(stock_reason=reason)
    MenuItem.objects.filter(stock_reason=reason).exclude(pk__in=ids).update(
        stock_reason=None
    )


# ============================================================
# MUTATIONS
# ============================================================

@strawberry.type
class InventoryMutation:

    # --------------------------------------------------------
    # CREATE CATEGORY
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.product.create")
    async def create_category(
        self,
        info:  Info,
        input: CreateCategoryInput,
    ) -> CategoryType:

        name = input.name.strip()
        if not name:
            raise GraphQLError("Category name is required")

        def run():
            cat, _ = Category.objects.get_or_create(
                name__iexact=name,
                defaults={"name": name},
            )
            return cat

        try:
            cat = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))

        return CategoryType(id=cat.id, name=cat.name)

    # --------------------------------------------------------
    # CREATE PRODUCT (standalone)
    # category is reloaded with select_related inside the
    # sync block so wrap_product never triggers a lazy DB
    # hit from an async context.
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.product.create")
    async def create_product(
        self,
        info:  Info,
        input: CreateProductInput,
    ) -> ProductType:

        def run():
            category = None
            if input.category_id:
                try:
                    category = Category.objects.get(pk=input.category_id)
                except Category.DoesNotExist:
                    raise ValueError("Category not found")

            product, _ = create_product_service(
                name=input.name,
                unit=input.unit,
                category=category,
                auto_deduct_on_sale=input.auto_deduct_on_sale,
                reorder_level=input.reorder_level,
                cost_per_unit=input.cost_per_unit,
                cost_packaging=input.cost_packaging,
            )

            # Reload with category pre-fetched so wrap_product
            # can access product.category without a lazy DB hit
            # from the async context.
            return (
                Product.objects
                .select_related("category")
                .get(pk=product.pk)
            )

        try:
            product = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))

        stock = await info.context.current_stock_loader.load(product.id)
        return wrap_product(product, float(stock or 0))

    # --------------------------------------------------------
    # CREATE PRODUCT WITH STOCK — ATOMIC
    # Same pattern: reload with select_related inside run().
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.product.create")
    async def create_product_with_stock(
        self,
        info:  Info,
        input: CreateProductWithStockInput,
    ) -> ProductType:

        employee = info.context.user

        def run():
            category = None
            if input.category_id:
                try:
                    category = Category.objects.get(pk=input.category_id)
                except Category.DoesNotExist:
                    raise ValueError("Category not found")

            result = create_product_with_stock_service(
                name=input.name,
                unit=input.unit,
                category=category,
                quantity=input.quantity,
                expense_item_id=int(input.expense_item_id),
                performed_by=employee,
                auto_deduct_on_sale=input.auto_deduct_on_sale,
                packaging=input.packaging,
                reorder_level=input.reorder_level,
            )

            # Reload with category pre-fetched
            return (
                Product.objects
                .select_related("category")
                .get(pk=result["product"].pk)
            )

        try:
            product = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))

        stock = await info.context.current_stock_loader.load(product.id)
        return wrap_product(product, float(stock or 0))

    # --------------------------------------------------------
    # UPDATE PRODUCT REORDER LEVEL (par level)
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.product.update")
    async def update_product_reorder_level(
        self,
        info:  Info,
        input: UpdateProductReorderLevelInput,
    ) -> ProductType:

        def run():
            try:
                product = Product.objects.select_related("category").get(
                    pk=input.product_id
                )
            except Product.DoesNotExist:
                raise ValueError("Product not found")

            if input.reorder_level is not None and input.reorder_level < 0:
                raise ValueError("Reorder level cannot be negative")

            product.reorder_level = input.reorder_level
            product.save(update_fields=["reorder_level", "updated_at"])
            return product

        try:
            product = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))

        stock = await info.context.current_stock_loader.load(product.id)
        return wrap_product(product, float(stock or 0))

    # --------------------------------------------------------
    # UPDATE PRODUCT COST (manual COGS input)
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.product.update")
    async def update_product_cost(
        self,
        info:  Info,
        input: UpdateProductCostInput,
    ) -> ProductType:

        def run():
            try:
                product = Product.objects.select_related("category").get(
                    pk=input.product_id
                )
            except Product.DoesNotExist:
                raise ValueError("Product not found")

            if input.cost_per_unit is None:
                raise ValueError("cost_per_unit is required")

            return update_product_cost_service(
                product=product,
                cost_per_unit=input.cost_per_unit,
                cost_packaging=input.cost_packaging,
            )

        try:
            product = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))

        stock = await info.context.current_stock_loader.load(product.id)
        return wrap_product(product, float(stock or 0))

    # --------------------------------------------------------
    # ADD STOCK FROM EXPENSE
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.in")
    async def add_stock_from_expense(
        self,
        info:  Info,
        input: AddStockFromExpenseInput,
    ) -> StockMovementType:

        employee = info.context.user

        try:
            return await sync_to_async(add_stock_from_expense_service)(
                product_id=int(input.product_id),
                quantity=input.quantity,
                expense_item_id=int(input.expense_item_id),
                performed_by=employee,
                packaging=input.packaging,
            )
        except Exception as e:
            raise GraphQLError(str(e))

    # --------------------------------------------------------
    # ADD STOCK (IN)
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.in")
    async def add_stock(
        self,
        info:  Info,
        input: AddStockInput,
    ) -> StockMovementType:

        employee = info.context.user

        try:
            product = await sync_to_async(Product.objects.get)(pk=input.product_id)
        except Product.DoesNotExist:
            raise GraphQLError("Product not found")

        expense_item_id = int(input.expense_item_id) if input.expense_item_id else None

        balance_return_for = None
        if input.balance_return_for_reason_id is not None:
            try:
                balance_return_for = await sync_to_async(
                    StockMovementReason.objects.get
                )(pk=input.balance_return_for_reason_id)
            except StockMovementReason.DoesNotExist:
                raise GraphQLError("balance_return_for reason not found")

        try:
            movement, _ = await sync_to_async(add_stock_service)(
                product=product,
                quantity=input.quantity,
                reason=input.reason,
                funded_by_business=input.funded_by_business,
                expense_item_id=expense_item_id,
                group_id=input.group_id,
                notes=input.notes,
                performed_by=employee,
                client_id=input.client_id,
                packaging=input.packaging,
                balance_return_for=balance_return_for,
                occurred_at=input.occurred_at,
            )
            return movement
        except Exception as e:
            raise GraphQLError(str(e))

    # --------------------------------------------------------
    # REMOVE STOCK (OUT)
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.out")
    async def remove_stock(
        self,
        info:  Info,
        input: RemoveStockInput,
    ) -> StockMovementType:

        employee = info.context.user

        try:
            product = await sync_to_async(Product.objects.get)(pk=input.product_id)
        except Product.DoesNotExist:
            raise GraphQLError("Product not found")

        try:
            movement, _ = await sync_to_async(remove_stock_service)(
                product=product,
                quantity=input.quantity,
                reason=input.reason,
                notes=input.notes,
                performed_by=employee,
                client_id=input.client_id,
                packaging=input.packaging,
                occurred_at=input.occurred_at,
            )
            return movement
        except Exception as e:
            raise GraphQLError(str(e))

    # --------------------------------------------------------
    # CREATE / UPDATE PRODUCT PACKAGING (unit conversion)
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.product.create")
    async def create_product_packaging(
        self,
        info:  Info,
        input: CreateProductPackagingInput,
    ) -> ProductPackagingType:

        try:
            product = await sync_to_async(Product.objects.get)(
                pk=input.product_id
            )
        except Product.DoesNotExist:
            raise GraphQLError("Product not found")

        try:
            packaging = await sync_to_async(create_product_packaging_service)(
                product=product,
                label=input.label,
                quantity_in_base=input.quantity_in_base,
                is_purchase_unit=input.is_purchase_unit,
                is_sale_unit=input.is_sale_unit,
                client_id=input.client_id,
            )
        except Exception as e:
            raise GraphQLError(str(e))

        return ProductPackagingType(
            id=packaging.id,
            label=packaging.label,
            quantity_in_base=float(packaging.quantity_in_base),
            is_purchase_unit=packaging.is_purchase_unit,
            is_sale_unit=packaging.is_sale_unit,
        )

    # --------------------------------------------------------
    # DELETE PRODUCT PACKAGING
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.product.create")
    async def delete_product_packaging(
        self,
        info:          Info,
        packaging_id:  strawberry.ID,
    ) -> bool:

        try:
            return await sync_to_async(delete_product_packaging_service)(
                packaging_id=int(packaging_id)
            )
        except Exception as e:
            raise GraphQLError(str(e))

    # --------------------------------------------------------
    # SUBMIT RECONCILIATION
    # Products from bulk_create don't have category cached —
    # reload them with select_related before wrap_product.
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.adjust")
    async def submit_reconciliation(
        self,
        info:  Info,
        input: SubmitReconciliationInput,
    ) -> List[StockReconciliationType]:

        employee = info.context.user

        counts = [
            {
                "product_id":       int(entry.product_id),
                "counted_quantity": entry.counted_quantity,
                "client_id":        entry.client_id,
            }
            for entry in input.counts
        ]

        def run():
            reconciliations, _created = submit_reconciliation_service(
                counts=counts,
                counted_by=employee,
                occurred_at=input.occurred_at,
            )
            # Reload each reconciliation's product with category
            recon_ids = [r.id for r in reconciliations]
            return list(
                StockReconciliation.objects
                .select_related("product", "product__category", "counted_by")
                .filter(pk__in=recon_ids)
                .order_by("id")
            )

        try:
            reconciliations = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))

        product_ids  = [r.product.id for r in reconciliations]
        stock_values = await info.context.current_stock_loader.load_many(product_ids)

        return [
            StockReconciliationType(
                id=r.id,
                product=wrap_product(r.product, float(stock or 0)),
                system_quantity=r.system_quantity,
                counted_quantity=r.counted_quantity,
                difference=r.difference,
                status=r.status,
                counted_at=r.counted_at,
                counted_by=r.counted_by,
                notes=r.notes,
                client_id=str(r.client_id) if r.client_id else None,
                occurred_at=r.occurred_at,
                is_backdated=r.is_backdated,
            )
            for r, stock in zip(reconciliations, stock_values)
        ]

    # --------------------------------------------------------
    # APPROVE RECONCILIATION
    # refresh_from_db() clears the category cache, so we
    # re-fetch with select_related after the approval.
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.adjust")
    async def approve_reconciliation(
        self,
        info:              Info,
        reconciliation_id: strawberry.ID,
    ) -> StockReconciliationType:

        employee = info.context.user

        def run():
            try:
                recon = StockReconciliation.objects.select_related(
                    "product", "product__category", "counted_by"
                ).get(pk=reconciliation_id)
            except StockReconciliation.DoesNotExist:
                raise ValueError("Reconciliation not found")

            approve_reconciliation_service(
                reconciliation=recon, approved_by=employee,
            )

            # Re-fetch after approval so status + product__category
            # are both fresh and cached
            return StockReconciliation.objects.select_related(
                "product", "product__category", "counted_by"
            ).get(pk=recon.pk)

        try:
            recon = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))

        stock = await info.context.current_stock_loader.load(recon.product.id)

        return StockReconciliationType(
            id=recon.id,
            product=wrap_product(recon.product, float(stock or 0)),
            system_quantity=recon.system_quantity,
            counted_quantity=recon.counted_quantity,
            difference=recon.difference,
            status=recon.status,
            counted_at=recon.counted_at,
            counted_by=recon.counted_by,
            notes=recon.notes,
            client_id=str(recon.client_id) if recon.client_id else None,
            occurred_at=recon.occurred_at,
            is_backdated=recon.is_backdated,
        )

    # --------------------------------------------------------
    # REJECT RECONCILIATION
    # Same pattern as approve — re-fetch with select_related.
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.adjust")
    async def reject_reconciliation(
        self,
        info:              Info,
        reconciliation_id: strawberry.ID,
        notes:             Optional[str] = None,
    ) -> StockReconciliationType:

        employee = info.context.user

        def run():
            try:
                recon = StockReconciliation.objects.select_related(
                    "product", "product__category", "counted_by"
                ).get(pk=reconciliation_id)
            except StockReconciliation.DoesNotExist:
                raise ValueError("Reconciliation not found")

            reject_reconciliation_service(
                reconciliation=recon, approved_by=employee, notes=notes,
            )

            # Re-fetch with category cached
            return StockReconciliation.objects.select_related(
                "product", "product__category", "counted_by"
            ).get(pk=recon.pk)

        try:
            recon = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))

        stock = await info.context.current_stock_loader.load(recon.product.id)

        return StockReconciliationType(
            id=recon.id,
            product=wrap_product(recon.product, float(stock or 0)),
            system_quantity=recon.system_quantity,
            counted_quantity=recon.counted_quantity,
            difference=recon.difference,
            status=recon.status,
            counted_at=recon.counted_at,
            counted_by=recon.counted_by,
            notes=recon.notes,
            client_id=str(recon.client_id) if recon.client_id else None,
            occurred_at=recon.occurred_at,
            is_backdated=recon.is_backdated,
        )

    # --------------------------------------------------------
    # CREATE STOCK MOVEMENT REASON
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.manage_reasons")
    async def create_stock_movement_reason(
        self,
        info:  Info,
        input: CreateStockMovementReasonInput,
    ) -> StockMovementReasonType:
        """
        Create a custom stock movement reason.
        Users have full control - no business type restrictions.
        """
        # Validate code uniqueness
        code = input.code.upper().strip()
        if not code:
            raise GraphQLError("Reason code is required")
        
        def run():
            if StockMovementReason.objects.filter(code=code).exists():
                raise ValueError(f"Reason code '{code}' already exists")
            
            # Validate at least one direction is set
            if not input.applies_to_in and not input.applies_to_out:
                raise ValueError("Reason must apply to IN, OUT, or both")
            
            # Validate verification permission if required
            if input.requires_verification and not (input.verification_permission or "").strip():
                raise ValueError("Verification permission is required when verification is enabled")

            verification_permission = input.verification_permission
            if (verification_permission or "").strip():
                verification_permission = _ensure_verification_permission(verification_permission)

            reason = StockMovementReason.objects.create(
                code=code,
                name=input.name.strip(),
                applies_to_in=input.applies_to_in,
                applies_to_out=input.applies_to_out,
                requires_expense=input.requires_expense,
                is_sale_related=input.is_sale_related,
                requires_verification=input.requires_verification,
                verification_permission=verification_permission,
                category=input.category,
                consumption_type=input.consumption_type,
                sort_order=input.sort_order,
                is_system=False,  # User-created
                is_active=True,
            )
            
            # Link to menu items and products if provided
            if input.linked_menu_item_ids is not None:
                from POS.models import MenuItem
                menu_items = MenuItem.objects.filter(pk__in=input.linked_menu_item_ids)
                reason.linked_menu_items.set(menu_items)
                _sync_menu_item_links(reason, input.linked_menu_item_ids)

            _sync_reason_products(
                reason, input.reason_products, input.linked_product_ids
            )

            return reason
        
        try:
            reason = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))
        
        return StockMovementReasonType(
            id=reason.id,
            code=reason.code,
            name=reason.name,
            applies_to_in=reason.applies_to_in,
            applies_to_out=reason.applies_to_out,
            requires_expense=reason.requires_expense,
            is_sale_related=reason.is_sale_related,
            requires_verification=reason.requires_verification,
            verification_permission=reason.verification_permission,
            category=reason.category,
            consumption_type=reason.consumption_type,
            sort_order=reason.sort_order,
            is_system=reason.is_system,
            is_active=reason.is_active,
            created_at=reason.created_at,
            updated_at=reason.updated_at,
        )

    # --------------------------------------------------------
    # UPDATE STOCK MOVEMENT REASON
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.manage_reasons")
    async def update_stock_movement_reason(
        self,
        info:  Info,
        input: UpdateStockMovementReasonInput,
    ) -> StockMovementReasonType:
        """
        Update a stock movement reason.
        The code cannot be changed; all other fields are updatable.
        """
        def run():
            try:
                reason = StockMovementReason.objects.get(pk=input.reason_id)
            except StockMovementReason.DoesNotExist:
                raise ValueError("Stock movement reason not found")
            
            # Update fields
            if input.name is not None:
                reason.name = input.name.strip()
            if input.applies_to_in is not None:
                reason.applies_to_in = input.applies_to_in
            if input.applies_to_out is not None:
                reason.applies_to_out = input.applies_to_out
            if input.requires_expense is not None:
                reason.requires_expense = input.requires_expense
            if input.is_sale_related is not None:
                reason.is_sale_related = input.is_sale_related
            if input.requires_verification is not None:
                reason.requires_verification = input.requires_verification
            if input.verification_permission is not None:
                reason.verification_permission = input.verification_permission
            if input.category is not None:
                reason.category = input.category
            if input.consumption_type is not None:
                reason.consumption_type = input.consumption_type
            if input.sort_order is not None:
                reason.sort_order = input.sort_order
            if input.is_active is not None:
                reason.is_active = input.is_active

            if reason.requires_verification and not (reason.verification_permission or "").strip():
                raise ValueError("Verification permission is required when verification is enabled")
            if (reason.verification_permission or "").strip():
                reason.verification_permission = _ensure_verification_permission(reason.verification_permission)

            reason.save()
            
            # Update links if provided
            if input.linked_menu_item_ids is not None:
                from POS.models import MenuItem
                menu_items = MenuItem.objects.filter(pk__in=input.linked_menu_item_ids)
                reason.linked_menu_items.set(menu_items)
                _sync_menu_item_links(reason, input.linked_menu_item_ids)

            _sync_reason_products(
                reason, input.reason_products, input.linked_product_ids
            )

            return reason
        
        try:
            reason = await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))
        
        return StockMovementReasonType(
            id=reason.id,
            code=reason.code,
            name=reason.name,
            applies_to_in=reason.applies_to_in,
            applies_to_out=reason.applies_to_out,
            requires_expense=reason.requires_expense,
            is_sale_related=reason.is_sale_related,
            requires_verification=reason.requires_verification,
            verification_permission=reason.verification_permission,
            category=reason.category,
            consumption_type=reason.consumption_type,
            sort_order=reason.sort_order,
            is_system=reason.is_system,
            is_active=reason.is_active,
            created_at=reason.created_at,
            updated_at=reason.updated_at,
        )

    # --------------------------------------------------------
    # DELETE STOCK MOVEMENT REASON
    # --------------------------------------------------------
    @strawberry.mutation
    @permission_required("inventory.stock.manage_reasons")
    async def delete_stock_movement_reason(
        self,
        info: Info,
        reason_id: strawberry.ID,
    ) -> bool:
        """
        Delete a stock movement reason.
        Cannot delete system reasons or reasons that have been used.
        """
        def run():
            try:
                reason = StockMovementReason.objects.get(pk=reason_id)
            except StockMovementReason.DoesNotExist:
                raise ValueError("Stock movement reason not found")
            
            # Cannot delete system reasons
            if reason.is_system:
                raise ValueError("Cannot delete system-generated reasons")
            
            # Cannot delete reasons that have been used
            if reason.movements.exists():
                raise ValueError("Cannot delete reason that has been used in stock movements")
            
            reason.delete()
            return True
        
        try:
            return await sync_to_async(run)()
        except Exception as e:
            raise GraphQLError(str(e))