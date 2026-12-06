# Generated manually: ReasonProduct BOM model replaces the
# StockMovementReason.linked_products M2M (which had no quantity).

import django.db.models.deletion
from django.db import migrations, models


def copy_linked_products_to_reason_products(apps, schema_editor):
    """Migrate existing linked_products M2M rows into ReasonProduct
    with a default quantity of 1 (base unit per portion)."""
    ReasonProduct = apps.get_model("inventory", "ReasonProduct")
    Through = apps.get_model(
        "inventory", "StockMovementReason_linked_products"
    )
    for row in Through.objects.all().iterator():
        ReasonProduct.objects.get_or_create(
            reason_id=row.stockmovementreason_id,
            product_id=row.product_id,
            defaults={"quantity": 1},
        )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0013_product_reorder_level"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReasonProduct",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("client_id", models.UUIDField(blank=True, db_index=True, null=True, unique=True)),
                ("quantity", models.DecimalField(decimal_places=3, help_text="Base units of the product consumed per single sale/portion of the reason.", max_digits=12)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "product",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reason_products",
                        to="inventory.product",
                    ),
                ),
                (
                    "reason",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reason_products",
                        to="inventory.stockmovementreason",
                    ),
                ),
            ],
            options={
                "ordering": ["product__name"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("reason", "product"), name="unique_reason_product"
                    )
                ],
            },
        ),
        migrations.RunPython(
            copy_linked_products_to_reason_products,
            noop_reverse,
        ),
        migrations.RemoveField(
            model_name="stockmovementreason",
            name="linked_products",
        ),
    ]
