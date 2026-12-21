# employees/migrations/0005_backfill_admin_is_superuser.py

from django.db import migrations


def set_admin_is_superuser(apps, schema_editor):
    """
    Grant is_superuser to every employee holding a role named "Admin".

    The tenant admin created at provisioning did not have this flag set,
    and permission bypasses previously relied on the role *name*. Setting
    the flag makes the bypass survive role renames. The name-based checks
    remain as a fallback, so this is safe to run on any schema.
    """
    Employee = apps.get_model("employees", "Employee")
    Role = apps.get_model("employees", "Role")
    EmployeeRole = apps.get_model("employees", "EmployeeRole")

    admin_role_ids = Role.objects.filter(
        name__iexact="Admin"
    ).values_list("id", flat=True)

    employee_ids = EmployeeRole.objects.filter(
        role_id__in=admin_role_ids
    ).values_list("employee_id", flat=True)

    Employee.objects.filter(
        id__in=employee_ids,
        is_superuser=False,
    ).update(is_superuser=True)


class Migration(migrations.Migration):

    dependencies = [
        ("employees", "0004_alter_employee_created_at"),
    ]

    operations = [
        migrations.RunPython(
            set_admin_is_superuser,
            migrations.RunPython.noop,
        ),
    ]
