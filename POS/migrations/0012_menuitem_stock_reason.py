# Generated manually: MenuItem.stock_reason FK + backfill from the
# legacy StockMovementReason.linked_menu_items M2M.

import django.db.models.deletion
from django.db import migrations, models


def populate_stock_reason(apps, schema_editor):
    """Copy legacy linked_menu_items M2M links onto MenuItem.stock_reason.
    If a menu item was linked to several reasons, the last row wins."""
    MenuItem = apps.get_model("POS", "MenuItem")
    Through = apps.get_model(
        "inventory", "StockMovementReason_linked_menu_items"
    )
    for row in Through.objects.all().iterator():
        MenuItem.objects.filter(pk=row.menuitem_id).update(
            stock_reason_id=row.stockmovementreason_id
        )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("POS", "0011_creditaccount_client_id_creditaccount_created_at_and_more"),
        ("inventory", "0014_reasonproduct_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="menuitem",
            name="stock_reason",
            field=models.ForeignKey(
                blank=True,
                help_text=(
                    "Stock movement reason used when this item deducts inventory. "
                    "Recipe items: stamps ingredient deductions. Manual items: "
                    "deducts the reason's product list (BOM) per sale."
                ),
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="menu_items",
                to="inventory.stockmovementreason",
            ),
        ),
        migrations.RunPython(populate_stock_reason, noop_reverse),
    ]
