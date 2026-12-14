# reports/types.py

from typing import List, Optional
from datetime import date
from decimal import Decimal

import strawberry


# ======================================================
# SALES REPORT
# ======================================================

@strawberry.type
class PaymentMethodBreakdownType:
    method: str
    total:  Decimal
    count:  int


@strawberry.type
class SalesDailyBreakdownType:
    date:            date
    revenue:         Decimal
    order_count:     int
    avg_order_value: Decimal


@strawberry.type
class SalesSummaryType:
    total_revenue:     Decimal
    order_count:       int
    avg_order_value:   Decimal
    refund_total:      Decimal
    credit_total:      Decimal
    net_revenue:       Decimal
    payment_breakdown: List[PaymentMethodBreakdownType]
    daily_breakdown:   List[SalesDailyBreakdownType]


# ======================================================
# PRODUCT PERFORMANCE REPORT
# ======================================================

@strawberry.type
class ProductPerformanceItemType:
    product_id:   strawberry.ID
    product_name: str
    units_sold:   Decimal
    revenue:      Decimal
    order_count:  int


# ======================================================
# EXPENSE REPORT
# ======================================================

@strawberry.type
class ExpenseDailyBreakdownType:
    date:        date
    total_spent: Decimal
    item_count:  int


@strawberry.type
class ExpenseSupplierBreakdownType:
    supplier_name: str
    total_spent:   Decimal
    item_count:    int


@strawberry.type
class ExpenseSummaryType:
    total_expenses:     Decimal
    total_paid:         Decimal
    total_outstanding:  Decimal
    daily_breakdown:    List[ExpenseDailyBreakdownType]
    supplier_breakdown: List[ExpenseSupplierBreakdownType]


# ======================================================
# STOCK HEALTH REPORT
# ======================================================

@strawberry.type
class StockHealthItemType:
    product_id:        strawberry.ID
    product_name:      str
    unit:              str
    current_stock:     Decimal
    status:            str
    reorder_level:     Optional[Decimal]
    avg_daily_usage:   Decimal
    stock_coverage_days: Optional[Decimal]
    total_in:          Decimal
    total_out:         Decimal
    total_adjustments: Decimal


# ======================================================
# PAYROLL REPORT
# ======================================================

@strawberry.type
class PayrollEmployeeSummaryType:
    employee_id:   strawberry.ID
    employee_name: str
    gross_amount:  Decimal
    net_amount:    Decimal
    total_paid:    Decimal
    balance:       Decimal
    status:        str


@strawberry.type
class PayrollSummaryType:
    total_gross:       Decimal
    total_net:         Decimal
    total_paid:        Decimal
    total_outstanding: Decimal
    per_employee:      List[PayrollEmployeeSummaryType]


# ======================================================
# ATTENDANCE REPORT
# Renamed from AttendanceSummaryType to avoid collision
# with hr/types.py which defines AttendanceSummaryType.
# ======================================================

@strawberry.type
class AttendanceEmployeeReportType:
    employee_id:        strawberry.ID
    employee_name:      str
    present:            int
    absent:             int
    late:               int
    half_day:           int
    on_leave:           int
    total_working_days: int


@strawberry.type
class AttendanceReportType:
    year:         int
    month:        int
    per_employee: List[AttendanceEmployeeReportType]


# ======================================================
# CREDIT EXPOSURE REPORT
# ======================================================

@strawberry.type
class CreditExposureItemType:
    receipt_number: str
    customer_name:  str
    customer_phone: Optional[str]
    credit_amount:  Decimal
    due_date:       date
    is_overdue:     bool


@strawberry.type
class CreditExposureSummaryType:
    total_credit:   Decimal
    overdue_count:  int
    overdue_amount: Decimal
    accounts:       List[CreditExposureItemType]


# ======================================================
# CASH POSITION REPORT
# ======================================================

@strawberry.type
class CashCategoryBreakdownType:
    category: str
    total:    Decimal
    count:    int


@strawberry.type
class CashPositionSummaryType:
    opening_cash:        Decimal
    cash_sales:          Decimal
    cash_in_movements:   Decimal
    cash_out_movements:  Decimal
    salary_cash_out:     Decimal
    expected_cash:       Decimal
    closing_cash:        Optional[Decimal]
    variance:            Optional[Decimal]
    out_by_category:     List[CashCategoryBreakdownType]


# ======================================================
# PROFIT & LOSS REPORT
# ======================================================

@strawberry.type
class ProfitLossDailyBreakdownType:
    date:           date
    revenue:        Decimal
    cogs:           Decimal
    gross_profit:   Decimal
    inventory_loss: Decimal


@strawberry.type
class InventoryLossReasonBreakdownType:
    reason_code:       Optional[str]
    reason_name:       Optional[str]
    category:          Optional[str]
    total_loss:        Decimal
    movement_count:    int
    uncosted_quantity: Decimal


@strawberry.type
class ProfitLossSummaryType:
    sales_revenue:                          Decimal
    refund_revenue:                         Decimal
    net_revenue:                            Decimal
    sales_cogs:                             Decimal
    refund_cogs:                            Decimal
    net_cogs:                               Decimal
    gross_profit:                           Decimal
    inventory_loss_total:                   Decimal
    gross_profit_after_inventory_losses:    Decimal
    inventory_purchases:                    Decimal
    operating_expenses:                     Decimal
    payroll_total:                          Decimal
    net_profit:                             Decimal
    gross_margin_percent:                   Optional[Decimal]
    receipts_with_zero_cogs:                int
    uncosted_revenue:                       Decimal
    uncosted_loss_quantity:                 Decimal
    inventory_loss_breakdown:               List[InventoryLossReasonBreakdownType]
    daily_breakdown:                        List[ProfitLossDailyBreakdownType]


# ======================================================
# POS VARIANCE / STOCK HEALTH REPORT
# ======================================================

@strawberry.type
class PosVarianceProductType:
    product_id:            strawberry.ID
    product_name:          str
    unit:                  str
    pos_implied_qty:       Decimal
    inventory_deducted_qty: Decimal
    variance_qty:          Decimal
    cost_per_unit:         Optional[Decimal]
    pos_implied_cost:      Decimal
    inventory_cost:        Decimal
    variance_cost:         Decimal
    not_deducted_movements: int
    status:                str


@strawberry.type
class PosVarianceReasonType:
    reason_id:        Optional[strawberry.ID]
    reason_code:      Optional[str]
    reason_name:      Optional[str]
    pos_menu_items:   int
    manual_out_qty:   Decimal
    manual_out_cost:  Decimal
    status:           str


@strawberry.type
class PosHealthIssueType:
    kind:            str
    product_id:      Optional[strawberry.ID]
    product_name:    Optional[str]
    menu_item_id:    Optional[strawberry.ID]
    menu_item_name:  Optional[str]
    reason_code:     Optional[str]
    receipt_number:  Optional[str]
    quantity:        Optional[Decimal]
    amount:          Optional[Decimal]
    message:         str


@strawberry.type
class PosVarianceSummaryType:
    pos_implied_qty:          Decimal
    inventory_deducted_qty:   Decimal
    variance_qty:             Decimal
    pos_implied_cost:         Decimal
    inventory_cost:           Decimal
    variance_cost:            Decimal
    uncosted_product_count:   int
    zero_cogs_receipt_count:  int
    unreconciled_movement_count: int
    shared_reason_count:      int
    product_rows:             List[PosVarianceProductType]
    reason_rows:              List[PosVarianceReasonType]
    issues:                   List[PosHealthIssueType]