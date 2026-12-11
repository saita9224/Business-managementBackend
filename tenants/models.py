# tenants/models.py

from django_tenants.models import TenantMixin, DomainMixin
from django.db import models
from django.utils import timezone
from django.contrib.auth.hashers import make_password, check_password
from datetime import timedelta


import os
import uuid


def tenant_logo_path(instance, filename):
    ext = filename.split('.')[-1]
    name_id = instance.id if instance.id else uuid.uuid4().hex[:8]
    filename = f"business_{name_id}_{uuid.uuid4().hex[:8]}.{ext}"
    return os.path.join('logos', filename)


class Business(TenantMixin):
    name       = models.CharField(max_length=200)
    logo       = models.ImageField(upload_to=tenant_logo_path, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    auto_create_schema = True

    # CHANGE (#2): without this, Business.delete() only removes the row
    # and leaves the actual PostgreSQL schema behind. This is required
    # for the rollback-on-failure cleanup in create_new_tenant_and_admin
    # to actually work.
    auto_drop_schema = True

    def __str__(self):
        return self.name



class Domain(DomainMixin):
    pass


class SuperAdmin(models.Model):
    email      = models.EmailField(unique=True, db_index=True)
    password   = models.CharField(max_length=255)
    name       = models.CharField(max_length=100)
    is_active  = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_login = models.DateTimeField(null=True, blank=True)

    class Meta:
        app_label  = 'tenants'
        verbose_name = 'Super Admin'

    def set_password(self, raw_password: str) -> None:
        self.password = make_password(raw_password)

    def check_password(self, raw_password: str) -> bool:
        return check_password(raw_password, self.password)

    def __str__(self):
        return f"SuperAdmin({self.email})"


class PendingRegistration(models.Model):
    email         = models.EmailField(unique=True, db_index=True)
    business_name = models.CharField(max_length=200)
    pin           = models.CharField(max_length=128)
    attempts      = models.PositiveSmallIntegerField(default=0)
    created_at    = models.DateTimeField(auto_now_add=True)
    expires_at    = models.DateTimeField()

    class Meta:
        app_label = 'tenants'

    def save(self, *args, **kwargs):
        if not self.pk:
            self.expires_at = timezone.now() + timedelta(minutes=30)
        super().save(*args, **kwargs)

    @property
    def is_expired(self) -> bool:
        return timezone.now() > self.expires_at

    def __str__(self):
        return f"PendingRegistration({self.email}, expires={self.expires_at})"


class PasswordResetRequest(models.Model):
    email       = models.EmailField(db_index=True)
    schema_name = models.CharField(max_length=63, blank=True, default="")
    pin         = models.CharField(max_length=128)
    attempts    = models.PositiveSmallIntegerField(default=0)
    created_at  = models.DateTimeField(auto_now_add=True)
    expires_at  = models.DateTimeField()

    class Meta:
        app_label = 'tenants'
        constraints = [
            models.UniqueConstraint(
                fields=['email', 'schema_name'],
                name='unique_password_reset_email_schema',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self.pk:
            self.expires_at = timezone.now() + timedelta(minutes=15)
        super().save(*args, **kwargs)

    @property
    def is_expired(self) -> bool:
        return timezone.now() > self.expires_at

    def __str__(self):
        return f"PasswordResetRequest({self.email}, expires={self.expires_at})"


# ======================================================
# CHANGE (#3): EmailIndex fast-path cache
# ======================================================
class EmailIndex(models.Model):
    """
    Fast-path lookup: email -> tenant schema(s).

    `schema_names` is the source of truth — a JSON list of every tenant
    schema where this email has an active employee (an email can exist
    in multiple businesses). `schema_name` is kept as the "primary"
    (first) schema for backward compatibility with older readers.
    Rows written before schema_names existed have an empty list; readers
    must fall back to [schema_name] in that case.
    """

    email        = models.EmailField(unique=True, db_index=True)
    schema_name  = models.CharField(max_length=63)
    schema_names = models.JSONField(default=list, blank=True)
    updated_at   = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'tenants'

    def __str__(self):
        return f"{self.email} -> {self.schema_names or self.schema_name}"