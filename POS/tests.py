from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from .models import Receipt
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
