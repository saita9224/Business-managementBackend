# Kitchen balance return support:
#  - StockMovement.balance_return_for links an IN "balance return" movement
#    to the sale-related OUT reason it offsets.
#  - Seed the system KITCHEN_RETURN reason used for those IN movements.

from django.db import migrations, models
import django.db.models.deletion


def create_kitchen_return_reason(apps, schema_editor):
    StockMovementReason = apps.get_model('inventory', 'StockMovementReason')
    StockMovementReason.objects.get_or_create(
        code='KITCHEN_RETURN',
        defaults={
            'name': 'Kitchen balance return',
            'applies_to_in': True,
            'applies_to_out': False,
            'requires_expense': False,
            'is_sale_related': True,
            'requires_verification': False,
            'category': 'ADJUSTMENT',
            'consumption_type': 'DIRECT',
            'sort_order': 8,
            'is_system': True,
            'is_active': True,
        },
    )


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0016_alter_category_updated_at_alter_product_created_at_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='stockmovement',
            name='balance_return_for',
            field=models.ForeignKey(
                blank=True,
                help_text=(
                    'For IN balance-return movements, the sale-related OUT '
                    'reason this return offsets (e.g. unused kitchen issue '
                    'returned to stock).'
                ),
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='balance_returns',
                to='inventory.stockmovementreason',
            ),
        ),
        migrations.RunPython(
            create_kitchen_return_reason,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
