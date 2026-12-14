from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from inventory.models import StockMovement

from .models import Receipt
from .non_pos import (
    _infer_from_usage,
    infer_sales_auto,
    infer_sales_from_stock_usage,
)
from .services import (
    _reason_consumption_rows,
    add_menu_order_item,
    delete_draft_receipt,
)


class ReasonConsumptionRowsTests(SimpleTestCase):
    def _reason(self, consumption_type, rid=7):
        return SimpleNamespace(id=rid, consumption_type=consumption_type)

    def _maps(self):
        product_a = SimpleNamespace(name="Chicken")
        product_b = SimpleNamespace(name="Rice")
        reason_products = {
            7: [
                SimpleNamespace(product=product_a, quantity=Decimal("0.2")),
                SimpleNamespace(product=product_b, quantity=Decimal("0.1")),
            ]
        }
        recipe = SimpleNamespace(id=42, name="Chicken Rice")
        recipe_product = SimpleNamespace(name="Flour")
        reason_recipes = {7: [recipe]}
        ingredients = {
            42: [
                SimpleNamespace(product=recipe_product, quantity=Decimal("0.5")),
            ]
        }
        return reason_products, reason_recipes, ingredients

    def test_direct_consumption_uses_bom_only(self):
        rp_map, rc_map, ing_map = self._maps()
        rows = _reason_consumption_rows(
            reason=self._reason("DIRECT"),
            reason_products_map=rp_map,
            reason_recipes_map=rc_map,
            ingredients_map=ing_map,
            menu_item_name="Special Platter",
        )
        self.assertEqual(len(rows), 2)
        self.assertTrue(all("Reason BOM" in r[2] for r in rows))

    def test_recipe_consumption_uses_linked_recipes_only(self):
        rp_map, rc_map, ing_map = self._maps()
        rows = _reason_consumption_rows(
            reason=self._reason("RECIPE"),
            reason_products_map=rp_map,
            reason_recipes_map=rc_map,
            ingredients_map=ing_map,
            menu_item_name="Special Platter",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], Decimal("0.5"))
        self.assertIn("Reason recipe Chicken Rice", rows[0][2])

    def test_mixed_consumption_uses_bom_and_recipes(self):
        rp_map, rc_map, ing_map = self._maps()
        rows = _reason_consumption_rows(
            reason=self._reason("MIXED"),
            reason_products_map=rp_map,
            reason_recipes_map=rc_map,
            ingredients_map=ing_map,
            menu_item_name="Special Platter",
        )
        self.assertEqual(len(rows), 3)

    def test_reason_without_sources_returns_no_rows(self):
        rows = _reason_consumption_rows(
            reason=self._reason("MIXED", rid=99),
            reason_products_map={},
            reason_recipes_map={},
            ingredients_map={},
            menu_item_name="Special Platter",
        )
        self.assertEqual(rows, [])


class POSMenuOrderItemTests(SimpleTestCase):
    @patch("POS.services._get_or_create_default_price_list")
    @patch("POS.services.OrderItem")
    def test_linked_menu_item_keeps_inventory_product_id(
        self,
        order_item_cls,
        get_price_list,
    ):
        get_price_list.return_value = object()

        def make_order_item(**kwargs):
            item = SimpleNamespace(**kwargs)
            item.full_clean = Mock()
            item.save = Mock()
            return item

        order_item_cls.side_effect = make_order_item
        menu_item = SimpleNamespace(
            product_id=123,
            name="Test Soda",
            price=Decimal("100.00"),
        )

        item = add_menu_order_item.__wrapped__(
            order=object(),
            menu_item=menu_item,
            quantity=2,
            sold_by=object(),
        )

        self.assertEqual(item.product_id, 123)
        self.assertEqual(item.line_total, Decimal("200.00"))

    @patch("POS.services._get_or_create_default_price_list")
    @patch("POS.services.OrderItem")
    def test_manual_menu_item_uses_zero_product_id(
        self,
        order_item_cls,
        get_price_list,
    ):
        get_price_list.return_value = object()

        def make_order_item(**kwargs):
            item = SimpleNamespace(**kwargs)
            item.full_clean = Mock()
            item.save = Mock()
            return item

        order_item_cls.side_effect = make_order_item
        menu_item = SimpleNamespace(
            product_id=None,
            name="Manual Service",
            price=Decimal("50.00"),
        )

        item = add_menu_order_item.__wrapped__(
            order=object(),
            menu_item=menu_item,
            quantity=1,
            sold_by=object(),
        )

        self.assertEqual(item.product_id, 0)


class POSDeleteDraftReceiptTests(SimpleTestCase):
    @patch("POS.services.CreditAccount")
    @patch("POS.services.Receipt.objects")
    def test_delete_draft_receipt_deletes_safe_draft(
        self,
        receipt_objects,
        credit_account_cls,
    ):
        receipt = SimpleNamespace(
            created_by_id=1,
            status=Receipt.DRAFT,
            submitted_at=None,
            payments=SimpleNamespace(exists=Mock(return_value=False)),
            delete=Mock(),
        )
        receipt_objects.select_for_update.return_value.get.return_value = receipt
        credit_account_cls.objects.filter.return_value.exists.return_value = False

        result = delete_draft_receipt.__wrapped__(
            receipt_id=10,
            deleted_by=SimpleNamespace(id=1, is_superuser=False),
        )

        self.assertTrue(result)
        receipt.delete.assert_called_once_with()

    @patch("POS.services.CreditAccount")
    @patch("POS.services.Receipt.objects")
    def test_delete_draft_receipt_rejects_non_draft(
        self,
        receipt_objects,
        credit_account_cls,
    ):
        receipt = SimpleNamespace(
            created_by_id=1,
            status=Receipt.PENDING,
            submitted_at=None,
            payments=SimpleNamespace(exists=Mock(return_value=False)),
            delete=Mock(),
        )
        receipt_objects.select_for_update.return_value.get.return_value = receipt
        credit_account_cls.objects.filter.return_value.exists.return_value = False

        with self.assertRaisesMessage(ValidationError, "Only draft receipts"):
            delete_draft_receipt.__wrapped__(
                receipt_id=10,
                deleted_by=SimpleNamespace(id=1, is_superuser=False),
            )

        receipt.delete.assert_not_called()

    @patch("POS.services.Receipt.objects")
    def test_delete_draft_receipt_rejects_other_users_draft(self, receipt_objects):
        receipt = SimpleNamespace(
            created_by_id=1,
            status=Receipt.DRAFT,
            submitted_at=None,
            payments=SimpleNamespace(exists=Mock(return_value=False)),
            delete=Mock(),
        )
        receipt_objects.select_for_update.return_value.get.return_value = receipt

        with self.assertRaisesMessage(ValidationError, "your own draft"):
            delete_draft_receipt.__wrapped__(
                receipt_id=10,
                deleted_by=SimpleNamespace(id=2, is_superuser=False),
            )

        receipt.delete.assert_not_called()


class NonPosInferenceTests(SimpleTestCase):
    def _reason(self):
        return SimpleNamespace(id=1, code="KITCHEN")

    def _products(self):
        return {
            1: SimpleNamespace(
                name="Meat", unit="kg", cost_per_unit=Decimal("300.00")
            )
        }

    def _candidate(self, item_id, name, price, meat_per_unit):
        return {
            "menu_item": SimpleNamespace(id=item_id),
            "name": name,
            "price": Decimal(str(price)),
            "ingredients": {1: Decimal(str(meat_per_unit))},
        }

    def test_invariant_recipes_average_to_same_revenue(self):
        usage = {1: Decimal("20")}
        candidates = [
            self._candidate(10, "Mix", 150, "0.125"),
            self._candidate(11, "Fry", 200, "0.1666666666666667"),
        ]

        result = _infer_from_usage(
            reason=self._reason(),
            usage=usage,
            products_map=self._products(),
            movement_ids=[100],
            candidates=candidates,
            actual_total=Decimal("24000"),
        )

        self.assertTrue(result["invariant"])
        self.assertFalse(result["ambiguous"])
        self.assertTrue(result["assumed"])
        self.assertEqual(result["estimated_revenue"], Decimal("24000.00"))
        self.assertEqual(result["implied_cogs"], Decimal("6000.00"))
        self.assertEqual(result["variance"], Decimal("0.00"))
        self.assertEqual(len(result["inferred_items"]), 2)

    def test_divergent_recipes_average_with_variance_warning(self):
        usage = {1: Decimal("20")}
        candidates = [
            self._candidate(10, "Mix", 150, "0.125"),
            self._candidate(11, "Fry", 300, "0.1666666666666667"),
        ]

        result = _infer_from_usage(
            reason=self._reason(),
            usage=usage,
            products_map=self._products(),
            movement_ids=[100],
            candidates=candidates,
            actual_total=Decimal("30000"),
        )

        self.assertFalse(result["invariant"])
        self.assertTrue(result["ambiguous"])
        self.assertTrue(result["assumed"])
        self.assertEqual(result["estimated_revenue"], Decimal("30000.00"))
        self.assertEqual(result["variance"], Decimal("0.00"))

    def test_unmatched_usage_raises(self):
        usage = {1: Decimal("20"), 2: Decimal("5")}
        products = self._products()
        products[2] = SimpleNamespace(
            name="Oil", unit="L", cost_per_unit=Decimal("100.00")
        )
        candidates = [self._candidate(10, "Mix", 150, "0.125")]

        with self.assertRaises(ValidationError):
            _infer_from_usage(
                reason=self._reason(),
                usage=usage,
                products_map=products,
                movement_ids=[100],
                candidates=candidates,
            )

    def test_balance_returns_reduce_usage_before_inference(self):
        reason = self._reason()
        product = self._products()[1]
        out = SimpleNamespace(
            id=1,
            movement_type=StockMovement.OUT,
            product_id=1,
            quantity=Decimal("20"),
            product=product,
        )
        balance_return = SimpleNamespace(
            id=2,
            movement_type=StockMovement.IN,
            product_id=1,
            quantity=Decimal("5"),
            product=product,
        )
        candidates = [self._candidate(10, "Mix", 150, "0.125")]

        with patch("POS.non_pos._linked_recipes", return_value=candidates):
            result = infer_sales_from_stock_usage(
                reason=reason,
                movements=[out],
                return_movements=[balance_return],
                actual_total=Decimal("18000"),
            )

        # 20kg issued - 5kg returned = 15kg consumed -> 120 Mix @ 150.
        self.assertEqual(result["estimated_revenue"], Decimal("18000.00"))
        self.assertEqual(result["implied_cogs"], Decimal("4500.00"))
        self.assertEqual(result["variance"], Decimal("0.00"))


class NonPosAutoInferenceTests(SimpleTestCase):
    def _movement(self, mid, reason_id, product_id, qty, product):
        return SimpleNamespace(
            id=mid,
            reason_id=reason_id,
            movement_type=StockMovement.OUT,
            product_id=product_id,
            quantity=Decimal(str(qty)),
            product=product,
        )

    def _reason(self, rid, code, ctype):
        return SimpleNamespace(id=rid, code=code, consumption_type=ctype)

    def _products(self):
        return {
            1: SimpleNamespace(
                name="Meat", unit="kg", cost_per_unit=Decimal("300.00")
            ),
            2: SimpleNamespace(
                name="Soda", unit="pcs", cost_per_unit=Decimal("50.00")
            ),
        }

    def _recipe_candidate(self):
        return {
            "menu_item": SimpleNamespace(id=10),
            "name": "Mix",
            "price": Decimal("150"),
            "ingredients": {1: Decimal("0.125")},
        }

    def _soda_item(self, stock_reason=None):
        return SimpleNamespace(
            id=20,
            product_id=2,
            name="Soda",
            price=Decimal("50"),
            stock_reason=stock_reason,
        )

    def test_auto_mode_merges_recipe_and_direct_reasons(self):
        products = self._products()
        reasons = {
            1: self._reason(1, "KITCHEN", "RECIPE"),
            2: self._reason(2, "SALE", "DIRECT"),
        }
        movements = [
            self._movement(1, 1, 1, "20", products[1]),
            self._movement(2, 2, 2, "10", products[2]),
        ]

        def linked_recipes(reason):
            return [self._recipe_candidate()] if reason.id == 1 else []

        with patch("POS.non_pos._linked_recipes", side_effect=linked_recipes), \
                patch("POS.non_pos._direct_menu_items", return_value=[self._soda_item()]):
            result = infer_sales_auto(
                movements=movements,
                reasons=reasons,
                actual_total=Decimal("24500"),
            )

        # Recipe: 20kg / 0.125 = 160 Mix @ 150 = 24000.
        # Direct: 10 Soda @ 50 = 500. Total 24500, COGS 6000 + 500.
        self.assertEqual(result["estimated_revenue"], Decimal("24500.00"))
        self.assertEqual(result["implied_cogs"], Decimal("6500.00"))
        self.assertEqual(result["variance"], Decimal("0.00"))
        self.assertEqual(len(result["inferred_items"]), 2)
        self.assertEqual(len(result["usage"]), 2)
        self.assertTrue(result["invariant"])
        self.assertFalse(result["ambiguous"])

    def test_auto_mode_nets_balance_returns_per_reason(self):
        products = self._products()
        reasons = {
            1: self._reason(1, "KITCHEN", "RECIPE"),
            2: self._reason(2, "SALE", "DIRECT"),
        }
        movements = [
            self._movement(1, 1, 1, "20", products[1]),
            self._movement(2, 2, 2, "10", products[2]),
        ]
        balance_return = SimpleNamespace(
            id=3,
            movement_type=StockMovement.IN,
            product_id=1,
            quantity=Decimal("5"),
            product=products[1],
            balance_return_for_id=1,
        )

        def linked_recipes(reason):
            return [self._recipe_candidate()] if reason.id == 1 else []

        with patch("POS.non_pos._linked_recipes", side_effect=linked_recipes), \
                patch("POS.non_pos._direct_menu_items", return_value=[self._soda_item()]):
            result = infer_sales_auto(
                movements=movements,
                reasons=reasons,
                actual_total=Decimal("18500"),
                return_movements=[balance_return],
            )

        # 20kg - 5kg returned = 15kg -> 120 Mix @ 150 = 18000; + 500 Soda.
        self.assertEqual(result["estimated_revenue"], Decimal("18500.00"))
        self.assertEqual(result["implied_cogs"], Decimal("5000.00"))
        self.assertEqual(result["variance"], Decimal("0.00"))

    def test_auto_mode_mixed_reason_falls_back_to_direct(self):
        products = self._products()
        reasons = {3: self._reason(3, "BAR", "MIXED")}
        movements = [self._movement(1, 3, 2, "10", products[2])]
        override = SimpleNamespace(id=3, is_active=True, applies_to_out=True)

        with patch("POS.non_pos._linked_recipes", return_value=[]), \
                patch("POS.non_pos._direct_menu_items", return_value=[self._soda_item(override)]):
            result = infer_sales_auto(
                movements=movements,
                reasons=reasons,
                actual_total=Decimal("500"),
            )

        self.assertEqual(result["estimated_revenue"], Decimal("500.00"))
        self.assertEqual(result["variance"], Decimal("0.00"))

    def test_auto_mode_unmatched_direct_product_raises(self):
        products = self._products()
        products[9] = SimpleNamespace(
            name="Mystery", unit="pcs", cost_per_unit=Decimal("10.00")
        )
        reasons = {2: self._reason(2, "SALE", "DIRECT")}
        movements = [self._movement(1, 2, 9, "3", products[9])]

        with patch("POS.non_pos._direct_menu_items", return_value=[]):
            with self.assertRaises(ValidationError):
                infer_sales_auto(movements=movements, reasons=reasons)
