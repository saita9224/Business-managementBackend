# COOKING is no longer a seeded system reason — not every business
# produces stock through a cooking/production step. Deactivate it in
# existing schemas so it disappears from reason pickers and cannot be
# used for new movements, while preserving historical movements that
# already reference it (the FK is PROTECT).

from django.db import migrations


def deactivate_cooking_reason(apps, schema_editor):
    StockMovementReason = apps.get_model('inventory', 'StockMovementReason')
    StockMovementReason.objects.filter(code='COOKING').update(is_active=False)


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0017_kitchen_balance_return'),
    ]

    operations = [
        migrations.RunPython(
            deactivate_cooking_reason,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
