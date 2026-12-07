"""
Bookkeeping for a database rebuild.

BuildRun, SourceFile and BuildStep are managed tables, pinned to public so a
build schema on the search path never shadows them. Chemical and
ChemicalDescription are unmanaged views onto whichever schema database.ini
currently names, for browsing from the admin.
"""

from datetime import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from .DBrequest import quote_schema


def default_schema_name(now=None, taken=None):
    """chem_YYYYMMDD, with a counter when the day already has a build."""
    now = now or datetime.now()
    stem = now.strftime("chem_%Y%m%d")
    if taken is None:
        taken = BuildRun.objects.filter(schema_name__startswith=stem).values_list(
            "schema_name", flat=True
        )
    taken = set(taken)
    if stem not in taken:
        return stem
    for suffix in range(2, 100):
        candidate = "%s_%d" % (stem, suffix)
        if candidate not in taken:
            return candidate
    raise ValueError("too many builds for one day")


def source_upload_path(instance, filename):
    return "run-%s/%s" % (instance.run_id, filename)


class BuildRun(models.Model):
    DRAFT = "draft"
    RUNNING = "running"
    READY = "ready"
    PROMOTED = "promoted"
    FAILED = "failed"
    STATUS = (
        (DRAFT, "Draft"),
        (RUNNING, "Running"),
        (READY, "Ready"),
        (PROMOTED, "Promoted"),
        (FAILED, "Failed"),
    )

    schema_name = models.CharField(
        max_length=63,
        unique=True,
        help_text="Lowercase letters, digits, and underscores. Hyphens are stored as underscores. Example: chem_20261202.",
    )
    status = models.CharField(max_length=16, choices=STATUS, default=DRAFT)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    jobs = models.PositiveSmallIntegerField(
        default=4, help_text="Worker processes for the descriptor and OPERA steps."
    )
    log_path = models.CharField(max_length=512, blank=True)
    message = models.TextField(blank=True)

    class Meta:
        db_table = '"public"."dbbuild_buildrun"'
        ordering = ("-created_at",)
        verbose_name = "build run"

    def __str__(self):
        return "%s (%s)" % (self.schema_name, self.status)

    def clean(self):
        super().clean()
        # Hyphens are not legal in a schema identifier. Keep the rest of the name.
        name = (self.schema_name or "").strip().replace("-", "_").lower()
        self.schema_name = name
        if not name:
            return
        try:
            quote_schema(name)
        except ValueError:
            raise ValidationError({
                "schema_name": (
                    "Use lowercase letters, digits, and underscores, "
                    "for example chem_20261202."
                ),
            })

    def save(self, *args, **kwargs):
        if not self.schema_name:
            self.schema_name = default_schema_name()
        else:
            self.schema_name = self.schema_name.strip().replace("-", "_").lower()
        quote_schema(self.schema_name)
        return super().save(*args, **kwargs)

    @property
    def is_busy(self):
        return self.status == self.RUNNING


class SourceFile(models.Model):
    DSSTOX_SDF = "dsstox_sdf"
    DRUGBANK_SDF = "drugbank_sdf"
    DTXSID_LIST = "dtxsid_list"
    KINDS = (
        (DSSTOX_SDF, "DSSTox SDF or zip"),
        (DRUGBANK_SDF, "DrugBank XML"),
        (DTXSID_LIST, "DTXSID list"),
    )

    run = models.ForeignKey(BuildRun, related_name="sources", on_delete=models.CASCADE)
    kind = models.CharField(max_length=16, choices=KINDS)
    upload = models.FileField(upload_to=source_upload_path)
    map_name = models.CharField(
        max_length=16,
        blank=True,
        help_text="Map for rows in a DTXSID list that do not name one themselves.",
    )
    checksum = models.CharField(max_length=64, blank=True)
    row_count = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = '"public"."dbbuild_sourcefile"'
        verbose_name = "source file"

    def __str__(self):
        return "%s: %s" % (self.get_kind_display(), self.upload.name)


class BuildStep(models.Model):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    STATUS = (
        (PENDING, "Pending"),
        (RUNNING, "Running"),
        (DONE, "Done"),
        (FAILED, "Failed"),
    )

    run = models.ForeignKey(BuildRun, related_name="steps", on_delete=models.CASCADE)
    name = models.CharField(max_length=32)
    position = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=16, choices=STATUS, default=PENDING)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    rows_done = models.BigIntegerField(default=0)
    rows_total = models.BigIntegerField(default=0)
    message = models.TextField(blank=True)

    class Meta:
        db_table = '"public"."dbbuild_buildstep"'
        ordering = ("position",)
        unique_together = (("run", "name"),)
        verbose_name = "build step"

    def __str__(self):
        return "%s %s" % (self.name, self.status)

    @property
    def progress(self):
        if not self.rows_total:
            return ""
        return "%d / %d" % (self.rows_done, self.rows_total)


class Chemical(models.Model):
    """Read-only view of chemicals in the schema database.ini names."""

    id = models.BigIntegerField(primary_key=True)
    smiles_origin = models.TextField(blank=True, null=True)
    smiles_clean = models.TextField(blank=True, null=True)
    inchikey = models.TextField(blank=True, null=True)
    dsstox_id = models.TextField(blank=True, null=True)
    drugbank_id = models.TextField(blank=True, null=True)
    casn = models.TextField(blank=True, null=True)
    name = models.TextField(blank=True, null=True)

    class Meta:
        managed = False
        db_table = "chemicals"
        verbose_name = "chemical"

    def __str__(self):
        return self.dsstox_id or self.drugbank_id or self.inchikey or str(self.id)


class ChemicalDescription(models.Model):
    """Read-only view of chemical_description in the active schema."""

    id = models.BigIntegerField(primary_key=True)
    inchikey = models.TextField(blank=True, null=True)
    map_name = models.TextField(blank=True, null=True)

    class Meta:
        managed = False
        db_table = "chemical_description"
        verbose_name = "chemical description"

    def __str__(self):
        return "%s on %s" % (self.inchikey, self.map_name)
