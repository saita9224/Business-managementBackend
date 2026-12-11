# reports/queries.py

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import List, Optional

import strawberry
from strawberry.types import Info
from asgiref.sync import sync_to_async
from django.db.models import (
    Sum, Count, Q, F,
    DecimalField,
)
from django.db.models.functions import TruncDate, Coalesce
from django.utils import timezone

from employees.decorators import permission_required

from .types import (
    SalesSummaryType,
    SalesDailyBreakdownType,
    PaymentMethodBreakdownType,
    ProductPerformanceItemType,
    ExpenseSummaryType,
    ExpenseDailyBreakdownType,
    ExpenseSupplierBreakdownType,
    StockHealthItemType,
    PayrollSummaryType,
    PayrollEmployeeSummaryType,
    AttendanceReportType,
    AttendanceEmployeeReportType,
    CreditExposureSummaryType,
    CreditExposureItemType,
    CashPositionSummaryType,
    CashCategoryBreakdownType,
    ProfitLossSummaryType,
    ProfitLossDailyBreakdownType,
    InventoryLossReasonBreakdownType,
)

ZERO = Decimal("0.00")


def _dec(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _datetime_range(start_date: date, end_date: date) -> tuple[datetime, datetime]:
    """Return timezone-aware [start, end) bounds for a date range."""
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(start_date, time.min), tz)
    end = timezone.make_aware(
        datetime.combine(end_date + timedelta(days=1), time.min), tz
    )
    return start, end


@strawberry.type
class ReportQuery:

    # ======================================================
    # SALES REPORT
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_sales")
    async def sales_report(
        self,
        info:       Info,
        start_date: date,
        end_date:   date,
    ) -> SalesSummaryType:

        def fetch():
            from POS.models import Receipt, Payment

            paid_statuses = [Receipt.PAID, Receipt.CREDIT]
            start_dt, end_dt = _datetime_range(start_date, end_date)

            revenue_qs = Receipt.objects.filter(
                status__in=paid_statuses,
                submitted_at__gte=start_dt,
                submitted_at__lt=end_dt,
            )

            revenue_agg = revenue_qs.aggregate(
                total_revenue=Coalesce(
                    Sum("total"), ZERO,
                    output_field=DecimalField()
                ),
                order_count=Count("id"),
            )

            total_revenue   = _dec(revenue_agg["total_revenue"])
            order_count     = revenue_agg["order_count"] or 0
            avg_order_value = (
                _dec(total_revenue / order_count)
                if order_count > 0 else ZERO
            )

            credit_agg = Receipt.objects.filter(
                status=Receipt.CREDIT,
                submitted_at__gte=start_dt,
                submitted_at__lt=end_dt,
            ).aggregate(
                total=Coalesce(Sum("total"), ZERO, output_field=DecimalField())
            )
            credit_total = _dec(credit_agg["total"])

            refund_agg = Receipt.objects.filter(
                status=Receipt.REFUNDED,
                refunded_at__gte=start_dt,
                refunded_at__lt=end_dt,
            ).aggregate(
                total=Coalesce(Sum("total"), ZERO, output_field=DecimalField())
            )
            refund_total = _dec(refund_agg["total"])
            net_revenue  = _dec(total_revenue - refund_total)

            payment_rows = (
                Payment.objects
                .filter(
                    receipt__status__in=[Receipt.PAID, Receipt.CREDIT, Receipt.OPEN],
                    created_at__gte=start_dt,
                    created_at__lt=end_dt,
                )
                .values("method")
                .annotate(
                    total=Coalesce(Sum("amount"), ZERO, output_field=DecimalField()),
                    count=Count("id"),
                )
                .order_by("-total")
            )

            payment_breakdown = [
                PaymentMethodBreakdownType(
                    method=row["method"],
                    total=_dec(row["total"]),
                    count=row["count"],
                )
                for row in payment_rows
            ]

            daily_rows = (
                revenue_qs
                .annotate(day=TruncDate("submitted_at"))
                .values("day")
                .annotate(
                    revenue=Coalesce(Sum("total"), ZERO, output_field=DecimalField()),
                    order_count=Count("id"),
                )
                .order_by("day")
            )

            daily_breakdown = [
                SalesDailyBreakdownType(
                    date=row["day"],
                    revenue=_dec(row["revenue"]),
                    order_count=row["order_count"],
                    avg_order_value=_dec(
                        row["revenue"] / row["order_count"]
                        if row["order_count"] > 0 else 0
                    ),
                )
                for row in daily_rows
            ]

            return SalesSummaryType(
                total_revenue=total_revenue,
                order_count=order_count,
                avg_order_value=avg_order_value,
                refund_total=refund_total,
                credit_total=credit_total,
                net_revenue=net_revenue,
                payment_breakdown=payment_breakdown,
                daily_breakdown=daily_breakdown,
            )

        return await sync_to_async(fetch)()


    # ======================================================
    # PRODUCT PERFORMANCE REPORT
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_sales")
    async def product_performance_report(
        self,
        info:       Info,
        start_date: date,
        end_date:   date,
        limit:      int = 20,
    ) -> List[ProductPerformanceItemType]:

        def fetch():
            from POS.models import OrderItem, Receipt

            start_dt, end_dt = _datetime_range(start_date, end_date)
            rows = (
                OrderItem.objects
                .filter(
                    order__receipt__status__in=[Receipt.PAID, Receipt.CREDIT],
                    order__receipt__submitted_at__gte=start_dt,
                    order__receipt__submitted_at__lt=end_dt,
                )
                .exclude(product_id=0)
                .values("product_id", "product_name")
                .annotate(
                    units_sold=Coalesce(
                        Sum("quantity"), ZERO,
                        output_field=DecimalField()
                    ),
                    revenue=Coalesce(
                        Sum("line_total"), ZERO,
                        output_field=DecimalField()
                    ),
                    order_count=Count("order__receipt", distinct=True),
                )
                .order_by("-revenue", "-units_sold")
                [:limit]
            )

            return [
                ProductPerformanceItemType(
                    product_id=str(row["product_id"]),
                    product_name=row["product_name"],
                    units_sold=_dec(row["units_sold"]),
                    revenue=_dec(row["revenue"]),
                    order_count=row["order_count"],
                )
                for row in rows
            ]

        return await sync_to_async(fetch)()


    # ======================================================
    # PROFIT & LOSS REPORT
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_sales")
    async def profit_loss_report(
        self,
        info:       Info,
        start_date: date,
        end_date:   date,
    ) -> ProfitLossSummaryType:

        def fetch():
            from POS.models import Receipt
            from inventory.models import StockMovement
            from expenses.models import ExpenseItem
            from hr.models import SalaryPayment

            start_dt, end_dt = _datetime_range(start_date, end_date)
            sales_statuses = [Receipt.PAID, Receipt.CREDIT, Receipt.REFUNDED]

            sales_qs = Receipt.objects.filter(
                submitted_at__gte=start_dt,
                submitted_at__lt=end_dt,
                status__in=sales_statuses,
            )
            sales_agg = sales_qs.aggregate(
                revenue=Coalesce(Sum("total"), ZERO, output_field=DecimalField()),
                cogs=Coalesce(Sum("cogs"), ZERO, output_field=DecimalField()),
            )
            sales_revenue = _dec(sales_agg["revenue"])
            sales_cogs    = _dec(sales_agg["cogs"])

            zero_agg = sales_qs.filter(total__gt=0, cogs=0).aggregate(
                count=Count("id"),
                revenue=Coalesce(Sum("total"), ZERO, output_field=DecimalField()),
            )
            receipts_with_zero_cogs = zero_agg["count"] or 0
            uncosted_revenue = _dec(zero_agg["revenue"])

            refund_qs = Receipt.objects.filter(
                status=Receipt.REFUNDED,
                refunded_at__gte=start_dt,
                refunded_at__lt=end_dt,
            )
            refund_agg = refund_qs.aggregate(
                revenue=Coalesce(Sum("total"), ZERO, output_field=DecimalField()),
                cogs=Coalesce(Sum("cogs"), ZERO, output_field=DecimalField()),
            )
            refund_revenue = _dec(refund_agg["revenue"])
            refund_cogs    = _dec(refund_agg["cogs"])

            net_revenue = _dec(sales_revenue - refund_revenue)
            net_cogs    = _dec(sales_cogs - refund_cogs)
            gross_profit = _dec(net_revenue - net_cogs)

            daily = {}

            def _bucket(day):
                return daily.setdefault(
                    day,
                    {"revenue": ZERO, "cogs": ZERO, "inventory_loss": ZERO},
                )

            sales_daily = (
                sales_qs
                .annotate(day=TruncDate("submitted_at"))
                .values("day")
                .annotate(
                    revenue=Coalesce(Sum("total"), ZERO, output_field=DecimalField()),
                    cogs=Coalesce(Sum("cogs"), ZERO, output_field=DecimalField()),
                )
            )
            for row in sales_daily:
                bucket = _bucket(row["day"])
                bucket["revenue"] += _dec(row["revenue"])
                bucket["cogs"] += _dec(row["cogs"])

            refund_daily = (
                refund_qs
                .annotate(day=TruncDate("refunded_at"))
                .values("day")
                .annotate(
                    revenue=Coalesce(Sum("total"), ZERO, output_field=DecimalField()),
                    cogs=Coalesce(Sum("cogs"), ZERO, output_field=DecimalField()),
                )
            )
            for row in refund_daily:
                bucket = _bucket(row["day"])
                bucket["revenue"] -= _dec(row["revenue"])
                bucket["cogs"] -= _dec(row["cogs"])

            loss_qs = (
                StockMovement.objects
                .filter(
                    movement_type=StockMovement.OUT,
                    occurred_at__gte=start_dt,
                    occurred_at__lt=end_dt,
                    expense_item__isnull=True,
                )
                .select_related("product", "reason")
            )

            tz = timezone.get_current_timezone()
            loss_map = {}
            inventory_loss_total = ZERO
            uncosted_loss_quantity = Decimal("0")

            for sm in loss_qs.iterator():
                reason = sm.reason
                reason_code = sm.reason_code or (reason.code if reason else None)

                if reason is not None and reason.is_sale_related:
                    continue
                if reason_code == StockMovement.SALE:
                    continue
                if reason is not None and reason.category in {"SALE", "TRANSFER"}:
                    continue

                qty = Decimal(str(sm.quantity or 0))
                cost = sm.product.cost_per_unit
                if cost is None:
                    loss = ZERO
                    uncosted_loss_quantity += qty
                else:
                    loss = (qty * cost).quantize(Decimal("0.01"))

                inventory_loss_total += loss

                day = sm.occurred_at.astimezone(tz).date() if sm.occurred_at else None
                if day is not None:
                    _bucket(day)["inventory_loss"] += loss

                key = (
                    reason_code or "UNKNOWN",
                    reason.name if reason else None,
                    reason.category if reason else None,
                )
                agg = loss_map.setdefault(
                    key,
                    {"total_loss": ZERO, "movement_count": 0, "uncosted_quantity": Decimal("0")},
                )
                agg["total_loss"] += loss
                agg["movement_count"] += 1
                if cost is None:
                    agg["uncosted_quantity"] += qty

            inventory_loss_breakdown = [
                InventoryLossReasonBreakdownType(
                    reason_code=code,
                    reason_name=name,
                    category=category,
                    total_loss=_dec(values["total_loss"]),
                    movement_count=values["movement_count"],
                    uncosted_quantity=values["uncosted_quantity"].quantize(Decimal("0.001")),
                )
                for (code, name, category), values in sorted(
                    loss_map.items(),
                    key=lambda item: (item[1]["total_loss"], item[1]["movement_count"]),
                    reverse=True,
                )
            ]

            daily_breakdown = [
                ProfitLossDailyBreakdownType(
                    date=day,
                    revenue=_dec(bucket["revenue"]),
                    cogs=_dec(bucket["cogs"]),
                    gross_profit=_dec(bucket["revenue"] - bucket["cogs"]),
                    inventory_loss=_dec(bucket["inventory_loss"]),
                )
                for day, bucket in sorted(daily.items())
            ]

            stock_in_expense_ids = StockMovement.objects.filter(
                movement_type=StockMovement.IN,
                expense_item__isnull=False,
            ).values("expense_item_id")

            expense_qs = ExpenseItem.objects.filter(
                expense_date__gte=start_date,
                expense_date__lte=end_date,
            )
            inventory_purchases = _dec(
                expense_qs.filter(id__in=stock_in_expense_ids).aggregate(
                    total=Coalesce(Sum("total_price"), ZERO, output_field=DecimalField())
                )["total"]
            )
            operating_expenses = _dec(
                expense_qs.exclude(id__in=stock_in_expense_ids).aggregate(
                    total=Coalesce(Sum("total_price"), ZERO, output_field=DecimalField())
                )["total"]
            )
            payroll_total = _dec(
                SalaryPayment.objects.filter(
                    paid_at__gte=start_dt,
                    paid_at__lt=end_dt,
                ).aggregate(
                    total=Coalesce(Sum("amount"), ZERO, output_field=DecimalField())
                )["total"]
            )

            inventory_loss_total = _dec(inventory_loss_total)
            gross_profit_after_inventory_losses = _dec(gross_profit - inventory_loss_total)
            net_profit = _dec(
                gross_profit_after_inventory_losses - operating_expenses - payroll_total
            )
            gross_margin_percent = (
                (gross_profit_after_inventory_losses / net_revenue * Decimal("100"))
                .quantize(Decimal("0.1"))
                if net_revenue > 0 else None
            )

            return ProfitLossSummaryType(
                sales_revenue=sales_revenue,
                refund_revenue=refund_revenue,
                net_revenue=net_revenue,
                sales_cogs=sales_cogs,
                refund_cogs=refund_cogs,
                net_cogs=net_cogs,
                gross_profit=gross_profit,
                inventory_loss_total=inventory_loss_total,
                gross_profit_after_inventory_losses=gross_profit_after_inventory_losses,
                inventory_purchases=inventory_purchases,
                operating_expenses=operating_expenses,
                payroll_total=payroll_total,
                net_profit=net_profit,
                gross_margin_percent=gross_margin_percent,
                receipts_with_zero_cogs=receipts_with_zero_cogs,
                uncosted_revenue=uncosted_revenue,
                uncosted_loss_quantity=uncosted_loss_quantity.quantize(Decimal("0.001")),
                inventory_loss_breakdown=inventory_loss_breakdown,
                daily_breakdown=daily_breakdown,
            )

        return await sync_to_async(fetch)()


    # ======================================================
    # EXPENSE REPORT
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_expenses")
    async def expense_report(
        self,
        info:       Info,
        start_date: date,
        end_date:   date,
    ) -> ExpenseSummaryType:

        def fetch():
            from expenses.models import ExpenseItem, ExpensePayment

            start_dt, end_dt = _datetime_range(start_date, end_date)
            expense_qs = ExpenseItem.objects.filter(
                expense_date__gte=start_date,
                expense_date__lte=end_date,
            )

            total_agg = expense_qs.aggregate(
                total_expenses=Coalesce(
                    Sum("total_price"), ZERO,
                    output_field=DecimalField()
                ),
            )
            total_expenses = _dec(total_agg["total_expenses"])

            paid_agg = ExpensePayment.objects.filter(
                paid_at__gte=start_dt,
                paid_at__lt=end_dt,
            ).aggregate(
                total_paid=Coalesce(
                    Sum("amount"), ZERO,
                    output_field=DecimalField()
                ),
            )
            total_paid        = _dec(paid_agg["total_paid"])
            total_outstanding = _dec(total_expenses - total_paid)

            daily_rows = (
                expense_qs
                .values("expense_date")
                .annotate(
                    total_spent=Coalesce(
                        Sum("total_price"), ZERO,
                        output_field=DecimalField()
                    ),
                    item_count=Count("id"),
                )
                .order_by("expense_date")
            )

            daily_breakdown = [
                ExpenseDailyBreakdownType(
                    date=row["expense_date"],
                    total_spent=_dec(row["total_spent"]),
                    item_count=row["item_count"],
                )
                for row in daily_rows
            ]

            supplier_rows = (
                expense_qs
                .values(supplier_name=F("supplier__name"))
                .annotate(
                    total_spent=Coalesce(
                        Sum("total_price"), ZERO,
                        output_field=DecimalField()
                    ),
                    item_count=Count("id"),
                )
                .order_by("-total_spent")
            )

            supplier_breakdown = [
                ExpenseSupplierBreakdownType(
                    supplier_name=row["supplier_name"] or "No Supplier",
                    total_spent=_dec(row["total_spent"]),
                    item_count=row["item_count"],
                )
                for row in supplier_rows
            ]

            return ExpenseSummaryType(
                total_expenses=total_expenses,
                total_paid=total_paid,
                total_outstanding=total_outstanding,
                daily_breakdown=daily_breakdown,
                supplier_breakdown=supplier_breakdown,
            )

        return await sync_to_async(fetch)()


    # ======================================================
    # STOCK HEALTH REPORT
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_inventory")
    async def stock_health_report(
        self,
        info:       Info,
        start_date: date,
        end_date:   date,
    ) -> List[StockHealthItemType]:

        def fetch():
            from inventory.models import Product, StockMovement

            start_dt, end_dt = _datetime_range(start_date, end_date)
            products = list(Product.objects.all().order_by("name"))

            all_time_movements = (
                StockMovement.objects
                .values("product_id")
                .annotate(
                    total_in=Coalesce(
                        Sum("quantity", filter=Q(movement_type=StockMovement.IN)),
                        ZERO, output_field=DecimalField()
                    ),
                    total_out=Coalesce(
                        Sum("quantity", filter=Q(movement_type=StockMovement.OUT)),
                        ZERO, output_field=DecimalField()
                    ),
                )
            )
            stock_map = {
                row["product_id"]: _dec(row["total_in"]) - _dec(row["total_out"])
                for row in all_time_movements
            }

            period_movements = (
                StockMovement.objects
                .filter(
                    occurred_at__gte=start_dt,
                    occurred_at__lt=end_dt,
                )
                .values("product_id")
                .annotate(
                    period_in=Coalesce(
                        Sum("quantity", filter=Q(movement_type=StockMovement.IN)),
                        ZERO, output_field=DecimalField()
                    ),
                    period_out=Coalesce(
                        Sum("quantity", filter=Q(movement_type=StockMovement.OUT)),
                        ZERO, output_field=DecimalField()
                    ),
                    period_adj=Coalesce(
                        Sum(
                            "quantity",
                            filter=(
                                Q(reason__category="ADJUSTMENT")
                                | Q(
                                    reason__isnull=True,
                                    reason_code=StockMovement.ADJUSTMENT,
                                )
                            ),
                        ),
                        ZERO, output_field=DecimalField()
                    ),
                )
            )
            period_map = {
                row["product_id"]: row
                for row in period_movements
            }

            # Trailing 30-day OUT usage → average daily consumption.
            # Used for the descriptive "days of stock" signal; the
            # reorder point itself will incorporate lead time later.
            usage_start = end_dt - timedelta(days=30)
            usage_rows = (
                StockMovement.objects
                .filter(
                    movement_type=StockMovement.OUT,
                    occurred_at__gte=usage_start,
                    occurred_at__lt=end_dt,
                )
                .values("product_id")
                .annotate(
                    total_out=Coalesce(
                        Sum("quantity"),
                        ZERO, output_field=DecimalField()
                    ),
                )
            )
            avg_daily_map = {
                row["product_id"]: _dec(row["total_out"]) / Decimal("30")
                for row in usage_rows
            }

            result = []
            for product in products:
                current_stock = stock_map.get(product.id, ZERO)
                period        = period_map.get(product.id, {})
                avg_daily     = avg_daily_map.get(product.id, ZERO)

                if current_stock <= 0:
                    status = "OUT"
                elif product.reorder_level is not None:
                    status = "LOW" if current_stock <= product.reorder_level else "OK"
                elif current_stock < 10:
                    status = "LOW"
                else:
                    status = "OK"

                result.append(
                    StockHealthItemType(
                        product_id=str(product.id),
                        product_name=product.name,
                        unit=product.unit,
                        current_stock=current_stock,
                        status=status,
                        reorder_level=product.reorder_level,
                        avg_daily_usage=_dec(avg_daily),
                        stock_coverage_days=(
                            (current_stock / avg_daily).quantize(Decimal("0.1"))
                            if avg_daily > 0 else None
                        ),
                        total_in=_dec(period.get("period_in", 0)),
                        total_out=_dec(period.get("period_out", 0)),
                        total_adjustments=_dec(period.get("period_adj", 0)),
                    )
                )

            return result

        return await sync_to_async(fetch)()


    # ======================================================
    # PAYROLL REPORT
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_payroll")
    async def payroll_report(
        self,
        info:  Info,
        year:  int,
        month: int,
    ) -> PayrollSummaryType:

        def fetch():
            from hr.models import SalaryRecord

            records = list(
                SalaryRecord.objects
                .filter(period_year=year, period_month=month)
                .select_related("employee")
                .order_by("employee__name")
            )

            total_gross       = ZERO
            total_net         = ZERO
            total_paid        = ZERO
            total_outstanding = ZERO
            per_employee      = []

            for r in records:
                total_gross       += _dec(r.gross_amount)
                total_net         += _dec(r.net_amount)
                total_paid        += _dec(r.total_paid)
                total_outstanding += _dec(r.balance)

                per_employee.append(
                    PayrollEmployeeSummaryType(
                        employee_id=str(r.employee_id),
                        employee_name=r.employee.name,
                        gross_amount=_dec(r.gross_amount),
                        net_amount=_dec(r.net_amount),
                        total_paid=_dec(r.total_paid),
                        balance=_dec(r.balance),
                        status=r.status,
                    )
                )

            return PayrollSummaryType(
                total_gross=total_gross,
                total_net=total_net,
                total_paid=total_paid,
                total_outstanding=total_outstanding,
                per_employee=per_employee,
            )

        return await sync_to_async(fetch)()


    # ======================================================
    # ATTENDANCE REPORT
    # Renamed to AttendanceReportType to avoid collision
    # with hr/types.py AttendanceSummaryType.
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_attendance")
    async def attendance_report(
        self,
        info:  Info,
        year:  int,
        month: int,
    ) -> AttendanceReportType:

        def fetch():
            from hr.models import (
                AttendanceRecord,
                EmployeeContract,
                LeaveRequest,
            )
            from hr.services import _working_days_in_month
            from employees.models import Employee
            from collections import defaultdict
            from datetime import date as date_cls
            import calendar

            _, total_days = calendar.monthrange(year, month)
            month_start   = date_cls(year, month, 1)
            month_end     = date_cls(year, month, total_days)

            employees = list(
                Employee.objects.filter(is_active=True).order_by("name")
            )

            records = list(
                AttendanceRecord.objects.filter(
                    date__year=year,
                    date__month=month,
                )
            )

            emp_records = defaultdict(list)
            for r in records:
                emp_records[r.employee_id].append(r)

            contracts = {
                c.employee_id: c
                for c in EmployeeContract.objects.filter(
                    employee__in=employees,
                    is_active=True,
                )
            }

            approved_leaves = list(
                LeaveRequest.objects.filter(
                    status=LeaveRequest.APPROVED,
                    start_date__lte=month_end,
                    end_date__gte=month_start,
                )
            )

            leave_map = defaultdict(int)
            for leave in approved_leaves:
                start = max(leave.start_date, month_start)
                end   = min(leave.end_date, month_end)
                leave_map[leave.employee_id] += (end - start).days + 1

            per_employee = []
            for emp in employees:
                emp_recs = emp_records[emp.id]
                contract = contracts.get(emp.id)

                present  = sum(1 for r in emp_recs if r.status == AttendanceRecord.PRESENT)
                absent   = sum(1 for r in emp_recs if r.status == AttendanceRecord.ABSENT)
                late     = sum(1 for r in emp_recs if r.status == AttendanceRecord.LATE)
                half_day = sum(1 for r in emp_recs if r.status == AttendanceRecord.HALF_DAY)
                on_leave = leave_map[emp.id]

                working_days = _working_days_in_month(
                    year, month,
                    contract.working_days_per_week if contract else 5,
                )

                per_employee.append(
                    AttendanceEmployeeReportType(
                        employee_id=str(emp.id),
                        employee_name=emp.name,
                        present=present,
                        absent=absent,
                        late=late,
                        half_day=half_day,
                        on_leave=on_leave,
                        total_working_days=working_days,
                    )
                )

            return AttendanceReportType(
                year=year,
                month=month,
                per_employee=per_employee,
            )

        return await sync_to_async(fetch)()


    # ======================================================
    # CREDIT EXPOSURE REPORT
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_credits")
    async def credit_exposure_report(
        self,
        info: Info,
    ) -> CreditExposureSummaryType:

        def fetch():
            from POS.models import CreditAccount

            today    = timezone.now().date()
            accounts = list(
                CreditAccount.objects
                .filter(is_settled=False)
                .select_related("receipt")
                .order_by("due_date")
            )

            total_credit   = ZERO
            overdue_amount = ZERO
            overdue_count  = 0
            items          = []

            for acc in accounts:
                is_overdue    = acc.due_date < today
                total_credit += _dec(acc.credit_amount)

                if is_overdue:
                    overdue_count  += 1
                    overdue_amount += _dec(acc.credit_amount)

                items.append(
                    CreditExposureItemType(
                        receipt_number=acc.receipt.receipt_number,
                        customer_name=acc.customer_name,
                        customer_phone=acc.customer_phone or None,
                        credit_amount=_dec(acc.credit_amount),
                        due_date=acc.due_date,
                        is_overdue=is_overdue,
                    )
                )

            return CreditExposureSummaryType(
                total_credit=total_credit,
                overdue_count=overdue_count,
                overdue_amount=overdue_amount,
                accounts=items,
            )

        return await sync_to_async(fetch)()

    # ======================================================
    # CASH POSITION REPORT
    # ======================================================

    @strawberry.field
    @permission_required("reports.view_cash")
    async def cash_position_report(
        self,
        info: Info,
        start_date: date,
        end_date: date,
        pos_session_id: Optional[strawberry.ID] = None,
    ) -> CashPositionSummaryType:

        def fetch():
            from POS.models import POSSession, Receipt, Payment, CashMovement
            from hr.models import SalaryPayment

            start_dt, end_dt = _datetime_range(start_date, end_date)
            session = None
            if pos_session_id is not None:
                try:
                    session = POSSession.objects.filter(pk=int(pos_session_id)).first()
                except (TypeError, ValueError):
                    session = POSSession.objects.filter(client_id=str(pos_session_id)).first()
            session_id_int = session.id if session else None
            use_session_filter = pos_session_id is not None

            session_qs = POSSession.objects.all()
            if use_session_filter:
                session_qs = (
                    session_qs.filter(pk=session_id_int)
                    if session_id_int is not None
                    else session_qs.none()
                )
            else:
                session_qs = session_qs.filter(opened_at__gte=start_dt, opened_at__lt=end_dt)

            opening_cash = _dec(
                session_qs.aggregate(
                    total=Coalesce(Sum("opening_cash"), ZERO, output_field=DecimalField())
                )["total"]
            )
            closed_sessions = session_qs.filter(closing_cash__isnull=False)
            closing_cash = (
                _dec(
                    closed_sessions.aggregate(
                        total=Coalesce(Sum("closing_cash"), ZERO, output_field=DecimalField())
                    )["total"]
                )
                if closed_sessions.exists()
                else None
            )

            payment_qs = Payment.objects.filter(
                method="CASH",
                receipt__status__in=[Receipt.PAID, Receipt.CREDIT, Receipt.OPEN, Receipt.REFUNDED],
            )
            if use_session_filter:
                payment_qs = (
                    payment_qs.filter(receipt__session_id=session_id_int)
                    if session_id_int is not None
                    else Payment.objects.none()
                )
            else:
                payment_qs = payment_qs.filter(created_at__gte=start_dt, created_at__lt=end_dt)

            cash_sales = _dec(
                payment_qs.aggregate(
                    total=Coalesce(Sum("amount"), ZERO, output_field=DecimalField())
                )["total"]
            )

            cm_qs = CashMovement.objects.filter(method=CashMovement.CASH)
            if use_session_filter:
                cm_qs = (
                    cm_qs.filter(pos_session_id=session_id_int)
                    if session_id_int is not None
                    else CashMovement.objects.none()
                )
            else:
                cm_qs = cm_qs.filter(occurred_at__gte=start_dt, occurred_at__lt=end_dt)

            cash_in_movements = _dec(
                cm_qs.filter(direction=CashMovement.IN).aggregate(
                    total=Coalesce(Sum("amount"), ZERO, output_field=DecimalField())
                )["total"]
            )
            cash_out_movements = _dec(
                cm_qs.filter(direction=CashMovement.OUT).aggregate(
                    total=Coalesce(Sum("amount"), ZERO, output_field=DecimalField())
                )["total"]
            )

            salary_cash_out = ZERO
            if not use_session_filter:
                salary_cash_out = _dec(
                    SalaryPayment.objects.filter(
                        payment_method=SalaryPayment.CASH,
                        paid_at__gte=start_dt,
                        paid_at__lt=end_dt,
                        cash_movements__isnull=True,
                    ).aggregate(
                        total=Coalesce(Sum("amount"), ZERO, output_field=DecimalField())
                    )["total"]
                )

            expected_cash = _dec(
                opening_cash + cash_sales + cash_in_movements - cash_out_movements - salary_cash_out
            )
            variance = _dec(closing_cash - expected_cash) if closing_cash is not None else None

            out_rows = (
                cm_qs.filter(direction=CashMovement.OUT)
                .values("category")
                .annotate(
                    total=Coalesce(Sum("amount"), ZERO, output_field=DecimalField()),
                    count=Count("id"),
                )
                .order_by("-total")
            )
            out_by_category = [
                CashCategoryBreakdownType(
                    category=row["category"],
                    total=_dec(row["total"]),
                    count=row["count"],
                )
                for row in out_rows
            ]

            return CashPositionSummaryType(
                opening_cash=opening_cash,
                cash_sales=cash_sales,
                cash_in_movements=cash_in_movements,
                cash_out_movements=cash_out_movements,
                salary_cash_out=salary_cash_out,
                expected_cash=expected_cash,
                closing_cash=closing_cash,
                variance=variance,
                out_by_category=out_by_category,
            )

        return await sync_to_async(fetch)()