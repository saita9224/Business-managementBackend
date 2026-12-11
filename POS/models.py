# POS/models.py

from django.db import models
from django.utils import timezone
from django.utils.text import slugify
from employees.models import Employee


class PriceList(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True, null=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class PriceListItem(models.Model):
    price_list = models.ForeignKey(
        PriceList,
        on_delete=models.CASCADE,
        related_name="items"
    )
    product_id = models.IntegerField()
    product_name = models.CharField(max_length=150)
    selling_price = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        unique_together = ("price_list", "product_id")

    def __str__(self):
        return f"{self.product_name} @ {self.selling_price}"


class POSSession(models.Model):
    client_id    = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    employee     = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="pos_sessions"
    )
    opened_at    = models.DateTimeField(auto_now_add=True, db_index=True)
    closed_at    = models.DateTimeField(null=True, blank=True, db_index=True)
    opening_cash = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    closing_cash = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    is_active    = models.BooleanField(default=True)

    class Meta:
        indexes = [
            models.Index(fields=["employee", "opened_at"]),
            models.Index(fields=["is_active", "opened_at"]),
        ]

    def __str__(self):
        return f"Session {self.id} - {self.employee.name}"


class Receipt(models.Model):

    DRAFT    = "DRAFT"
    PENDING  = "PENDING"
    OPEN     = "OPEN"
    PAID     = "PAID"
    CREDIT   = "CREDIT"
    REFUNDED = "REFUNDED"

    STATUS_CHOICES = [
        (DRAFT,    "Draft"),
        (PENDING,  "Pending"),
        (OPEN,     "Open"),
        (PAID,     "Paid"),
        (CREDIT,   "Credit"),
        (REFUNDED, "Refunded"),
    ]

    receipt_number = models.CharField(max_length=50, unique=True)
    client_id      = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    session = models.ForeignKey(
        POSSession,
        on_delete=models.PROTECT,
        related_name="receipts"
    )
    created_by = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="created_receipts"
    )
    subtotal     = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    discount     = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total        = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cogs         = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Cost of goods sold for this receipt")
    status       = models.CharField(max_length=20, choices=STATUS_CHOICES, default=DRAFT)
    table_note   = models.CharField(max_length=100, blank=True, default="")
    submitted_at = models.DateTimeField(null=True, blank=True)

    refund_reason = models.TextField(blank=True, null=True)
    refunded_by   = models.ForeignKey(
        Employee,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="refunded_receipts"
    )
    refunded_at = models.DateTimeField(null=True, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["session", "created_at"]),
            models.Index(fields=["status", "submitted_at"]),
            models.Index(fields=["created_at"]),
            models.Index(fields=["created_by", "status", "created_at"]),
        ]

    def __str__(self):
        return self.receipt_number


class Order(models.Model):
    receipt = models.ForeignKey(
        Receipt,
        on_delete=models.CASCADE,
        related_name="orders"
    )
    created_by  = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="orders"
    )
    client_id   = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    is_saved    = models.BooleanField(default=True)
    is_refunded = models.BooleanField(default=False)
    created_at  = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["receipt", "created_at"]),
        ]

    def __str__(self):
        return f"Order {self.id} ({self.receipt.receipt_number})"


class OrderItem(models.Model):
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items"
    )
    product_id   = models.IntegerField()
    product_name = models.CharField(max_length=150)
    price_list   = models.ForeignKey(PriceList, on_delete=models.PROTECT)
    quantity     = models.DecimalField(max_digits=10, decimal_places=2)

    listed_price = models.DecimalField(max_digits=12, decimal_places=2)
    final_price  = models.DecimalField(max_digits=12, decimal_places=2)
    line_total   = models.DecimalField(max_digits=12, decimal_places=2)

    price_overridden      = models.BooleanField(default=False)
    price_override_by     = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        null=True, blank=True,
        related_name="price_overrides"
    )
    price_override_reason = models.CharField(max_length=255, null=True, blank=True)

    sold_by = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        null=True, blank=True,
        related_name="sold_items"
    )

    menu_item = models.ForeignKey(
        "MenuItem",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="order_items",
    )
    client_id = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["order", "created_at"]),
        ]

    def __str__(self):
        return f"{self.product_name} x {self.quantity}"


class Payment(models.Model):
    receipt = models.ForeignKey(
        Receipt,
        on_delete=models.CASCADE,
        related_name="payments"
    )
    method = models.CharField(
        max_length=20,
        choices=[("CASH", "Cash"), ("MPESA", "Mpesa"), ("CARD", "Card")]
    )
    amount      = models.DecimalField(max_digits=12, decimal_places=2)
    client_id   = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    received_by = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="payments_received"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["receipt", "created_at"]),
            models.Index(fields=["created_at"]),
        ]

    def __str__(self):
        return f"{self.method} - {self.amount}"


class CreditAccount(models.Model):
    client_id = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    receipt = models.OneToOneField(
        Receipt,
        on_delete=models.CASCADE,
        related_name="credit_account"
    )
    customer_name  = models.CharField(max_length=150)
    customer_phone = models.CharField(max_length=30, blank=True)
    credit_amount  = models.DecimalField(max_digits=12, decimal_places=2)
    due_date       = models.DateField()
    approved_by    = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="approved_credits"
    )
    is_settled = models.BooleanField(default=False)
    settled_by = models.ForeignKey(
        Employee,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="settled_credits"
    )
    settled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["is_settled", "due_date"]),
        ]

    def __str__(self):
        return f"Credit {self.receipt.receipt_number}"


class POSStockMovement(models.Model):
    receipt = models.ForeignKey(
        Receipt,
        on_delete=models.CASCADE,
        related_name="stock_movements"
    )
    product = models.ForeignKey(
        "inventory.Product",
        on_delete=models.PROTECT,
        related_name="pos_movements"
    )
    quantity                = models.DecimalField(max_digits=12, decimal_places=3)
    deducted_from_inventory = models.BooleanField(default=False)
    notes                   = models.TextField(blank=True, null=True)
    performed_by            = models.ForeignKey(
        Employee,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="pos_stock_movements"
    )
    menu_item = models.ForeignKey(
        "MenuItem",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="stock_movements",
    )
    order_item = models.ForeignKey(
        "OrderItem",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="stock_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["receipt", "created_at"]),
            models.Index(fields=["product", "created_at"]),
        ]

    def __str__(self):
        return f"Stock OUT {self.product.name} ({self.quantity})"


class MenuCategory(models.Model):
    """
    Business-defined POS menu category.
    The key is stable for filters/API use; label is the display name.
    """

    key        = models.SlugField(max_length=80, unique=True)
    label      = models.CharField(max_length=100, unique=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ["label"]

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = slugify(self.label or "")[:80]
        super().save(*args, **kwargs)

    def __str__(self):
        return self.label


class MenuItem(models.Model):
    """
    Represents an item on the business menu.
    - Inventory-linked (product set): stock IS deducted on sale.
    - Manual (product None): no inventory linkage, no stock deduction.
    is_pinned=True items always appear first in the frequent items row.
    category is set explicitly by staff via the Menu Manager — no
    name inference. Defaults to OTHER until staff categorise the item.
    """

    FOOD    = "food"
    DRINKS  = "drinks"
    SNACKS  = "snacks"
    OTHER   = "other"

    name         = models.CharField(max_length=150)
    emoji        = models.CharField(max_length=10, default="🛒")
    price        = models.DecimalField(max_digits=12, decimal_places=2)
    is_available = models.BooleanField(default=True)
    is_pinned    = models.BooleanField(default=False)
    category     = models.CharField(
        max_length=80,
        default=OTHER,
    )

    product = models.OneToOneField(
        "inventory.Product",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="menu_item",
    )
    stock_reason = models.ForeignKey(
        "inventory.StockMovementReason",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="menu_items",
        help_text=(
            "Stock movement reason used when this item deducts inventory. "
            "Recipe items: stamps ingredient deductions. Manual items: "
            "deducts the reason's product list (BOM) per sale."
        ),
    )
    client_id = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ["-is_pinned", "name"]
        indexes = [
            models.Index(fields=["is_available", "price"]),
            models.Index(fields=["category", "is_available"]),
        ]

    def __str__(self):
        return f"{self.emoji} {self.name}"


class MenuItemIngredient(models.Model):
    """
    Bill-of-materials row: one unit of the parent MenuItem consumes
    `quantity` units (in the ingredient product's BASE unit) of `product`.
    Quantities are per single sale of the menu item - multiply by the
    order quantity at deduction time.
    """

    menu_item = models.ForeignKey(
        MenuItem,
        on_delete=models.CASCADE,
        related_name="ingredients",
    )
    product = models.ForeignKey(
        "inventory.Product",
        on_delete=models.PROTECT,
        related_name="used_in_recipes",
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    client_id = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["product__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["menu_item", "product"],
                name="unique_menu_item_ingredient_product",
            ),
        ]

    def __str__(self):
        return f"{self.menu_item.name} -> {self.product.name} x {self.quantity}"


class CashMovement(models.Model):
    """
    Explicit cash-in / cash-out ledger attached to POS (e.g. petty cash,
    owner draws, safe drops, cash refunds, cash supplier/salary payments).
    """

    IN  = "IN"
    OUT = "OUT"
    DIRECTION_CHOICES = [
        (IN,  "In"),
        (OUT, "Out"),
    ]

    CASH_SALE        = "CASH_SALE"
    CASH_REFUND      = "CASH_REFUND"
    SUPPLIER_PAYMENT = "SUPPLIER_PAYMENT"
    SALARY_PAYMENT   = "SALARY_PAYMENT"
    PETTY_CASH       = "PETTY_CASH"
    OWNER_DRAW       = "OWNER_DRAW"
    SAFE_DROP        = "SAFE_DROP"
    OTHER            = "OTHER"

    CATEGORY_CHOICES = [
        (CASH_SALE,        "Cash Sale"),
        (CASH_REFUND,      "Cash Refund"),
        (SUPPLIER_PAYMENT, "Supplier Payment"),
        (SALARY_PAYMENT,   "Salary Payment"),
        (PETTY_CASH,       "Petty Cash"),
        (OWNER_DRAW,       "Owner Draw"),
        (SAFE_DROP,        "Safe Drop"),
        (OTHER,            "Other"),
    ]

    CASH          = "CASH"
    MPESA         = "MPESA"
    BANK_TRANSFER = "BANK_TRANSFER"
    CARD          = "CARD"

    METHOD_CHOICES = [
        (CASH,          "Cash"),
        (MPESA,         "M-Pesa"),
        (BANK_TRANSFER, "Bank Transfer"),
        (CARD,          "Card"),
    ]

    client_id = models.UUIDField(null=True, blank=True, unique=True, db_index=True)
    pos_session = models.ForeignKey(
        POSSession,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cash_movements",
    )
    recorded_by = models.ForeignKey(
        Employee,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cash_movements",
    )
    direction   = models.CharField(max_length=10, choices=DIRECTION_CHOICES)
    category    = models.CharField(max_length=30, choices=CATEGORY_CHOICES)
    amount      = models.DecimalField(max_digits=12, decimal_places=2)
    method      = models.CharField(max_length=20, choices=METHOD_CHOICES, default=CASH)
    reference   = models.CharField(max_length=100, null=True, blank=True)
    notes       = models.TextField(blank=True, default="")
    occurred_at = models.DateTimeField(default=timezone.now)
    created_at  = models.DateTimeField(auto_now_add=True)
    # True when occurred_at falls on a past business date (backfilled entry)
    is_backdated = models.BooleanField(default=False)

    receipt = models.ForeignKey(
        Receipt,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cash_movements",
    )
    expense_payment = models.ForeignKey(
        "expenses.ExpensePayment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cash_movements",
    )
    salary_payment = models.ForeignKey(
        "hr.SalaryPayment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cash_movements",
    )

    class Meta:
        ordering = ["-occurred_at"]
        indexes = [
            models.Index(fields=["pos_session", "occurred_at"]),
            models.Index(fields=["direction", "occurred_at"]),
            models.Index(fields=["category", "occurred_at"]),
            models.Index(fields=["created_at"]),
        ]
        constraints = [
            models.CheckConstraint(
                check=models.Q(amount__gt=0),
                name="cash_movement_amount_gt_zero",
            )
        ]

    def __str__(self):
        return f"{self.direction} {self.category} {self.amount} ({self.method})"
