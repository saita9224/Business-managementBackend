# POS/management/commands/backfill_receipt_cogs.py

"""
Recompute and store Receipt.cogs for receipts submitted before the
cogs column existed (migration POS.0008), which still carry the
default value 0.

Receipts that already have cogs > 0 are assumed correct (computed at
submit time) and are skipped. Receipts whose recomputed COGS is
legitimately 0 are left untouched, so the command is idempotent.

Usage:
    python manage.py backfill_receipt_cogs --all-tenants --dry-run
    python manage.py backfill_receipt_cogs --all-tenants
"""

from django.core.management.base import BaseCommand
from django_tenants.utils import schema_context, get_tenant_model

from POS.models import Receipt
from POS.services import compute_receipt_cogs


class Command(BaseCommand):
    help = (
        "Backfill Receipt.cogs for submitted receipts that predate the "
        "cogs snapshot feature."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--all-tenants",
            action="store_true",
            help="Run inside every tenant schema (default: current schema only).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without writing to the database.",
        )

    def _backfill_schema(self, dry_run: bool) -> tuple[int, int]:
        qs = (
            Receipt.objects
            .filter(submitted_at__isnull=False)
            .exclude(status=Receipt.DRAFT)
            .exclude(cogs__gt=0)
            .order_by("id")
        )
        total = qs.count()
        updated = 0
        for receipt in qs.iterator():
            cogs = compute_receipt_cogs(receipt)
            if cogs == receipt.cogs:
                continue
            if not dry_run:
                receipt.cogs = cogs
                receipt.save(update_fields=["cogs", "updated_at"])
            updated += 1
            self.stdout.write(
                f"  receipt {receipt.id} ({receipt.receipt_number}): "
                f"cogs {receipt.cogs} -> {cogs}"
            )
        return updated, total

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        if dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN — no changes will be written."))

        if options["all_tenants"]:
            tenant_model = get_tenant_model()
            tenants = tenant_model.objects.exclude(schema_name="public")
            if not tenants.exists():
                self.stderr.write(self.style.ERROR("No tenants found."))
                return
            for tenant in tenants:
                self.stdout.write(f"── {tenant.name} (schema: {tenant.schema_name})")
                try:
                    with schema_context(tenant.schema_name):
                        updated, total = self._backfill_schema(dry_run)
                except Exception as exc:
                    self.stderr.write(
                        self.style.ERROR(
                            f"  Failed for {tenant.schema_name}: {exc}"
                        )
                    )
                    continue
                self.stdout.write(f"   scanned {total}, updated {updated}")
        else:
            updated, total = self._backfill_schema(dry_run)
            self.stdout.write(
                self.style.SUCCESS(f"Done — scanned {total}, updated {updated}")
            )
