from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("POS", "0014_alter_creditaccount_created_at_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="menuitem",
            name="client_id",
            field=models.UUIDField(blank=True, db_index=True, null=True, unique=True),
        ),
    ]
