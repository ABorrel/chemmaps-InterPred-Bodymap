"""
The admin is the whole interface to a rebuild: upload the sources, start the
build, watch the steps, then hand the finished schema to dev or to production.
"""

from hashlib import sha256
from os import path

from django.contrib import admin, messages
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import path as url_path
from django.urls import reverse
from django.utils.html import format_html

from .DBrequest import BuildDB, map_counts
from .launcher import start_build, start_script
from .models import (
    BuildRun,
    BuildStep,
    Chemical,
    ChemicalDescription,
    SourceFile,
    default_schema_name,
)

LOG_TAIL = 60


def _tail(file_path, lines=LOG_TAIL):
    if not file_path or not path.exists(file_path):
        return ""
    with open(file_path, "r", errors="replace") as handle:
        return "".join(handle.readlines()[-lines:])


class SourceFileInline(admin.TabularInline):
    model = SourceFile
    extra = 1
    fields = ("kind", "upload", "map_name", "row_count", "checksum")
    readonly_fields = ("row_count", "checksum")


class BuildStepInline(admin.TabularInline):
    model = BuildStep
    extra = 0
    can_delete = False
    fields = ("position", "name", "status", "progress", "started_at", "finished_at", "message")
    readonly_fields = fields
    ordering = ("position",)

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(BuildRun)
class BuildRunAdmin(admin.ModelAdmin):
    list_display = ("schema_name", "status", "created_at", "started_at", "finished_at", "created_by")
    list_filter = ("status",)
    search_fields = ("schema_name",)
    inlines = (SourceFileInline, BuildStepInline)
    readonly_fields = ("status", "created_by", "created_at", "started_at", "finished_at",
                       "log_path", "message", "schema_contents", "log")
    fields = ("schema_name", "jobs", "status", "message", "schema_contents", "log",
              "created_by", "created_at", "started_at", "finished_at", "log_path")
    actions = ("start_build_action", "rebuild_dev_action", "promote_action", "reset_failed_action")
    change_form_template = "admin/dbbuild/buildrun/change_form.html"

    def get_urls(self):
        info = (self.opts.app_label, self.opts.model_name)
        custom = [
            url_path(
                "<path:object_id>/progress/",
                self.admin_site.admin_view(self.progress_view),
                name="%s_%s_progress" % info,
            ),
        ]
        return custom + super().get_urls()

    def progress_view(self, request, object_id):
        run = self.get_object(request, object_id)
        if run is None:
            return JsonResponse({"error": "missing"}, status=404)
        steps = []
        for step in run.steps.order_by("position"):
            if step.rows_total:
                percent = round(1000 * step.rows_done / step.rows_total) / 10
                percent = min(100, percent)
            elif step.status == BuildStep.DONE:
                percent = 100
            elif step.status == BuildStep.PENDING:
                percent = 0
            else:
                percent = None
            message = step.message
            if step.name == "descriptors" and step.rows_total:
                message = "%d of %d now have descriptors" % (step.rows_done, step.rows_total)
            steps.append({
                "name": step.name,
                "status": step.status,
                "rows_done": step.rows_done,
                "rows_total": step.rows_total,
                "percent": percent,
                "message": message,
            })
        return JsonResponse({
            "status": run.status,
            "message": run.message,
            "steps": steps,
        })

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = extra_context or {}
        extra_context["show_promote"] = request.user.is_superuser and object_id is not None
        if object_id:
            run = self.get_object(request, object_id)
            extra_context["run_status"] = run.status if run else ""
            extra_context["progress_url"] = reverse(
                "admin:dbbuild_buildrun_progress", args=[object_id]
            )
        return super().changeform_view(request, object_id, form_url, extra_context)

    def response_change(self, request, obj):
        if "_promote" in request.POST:
            self._promote_one(request, obj)
            return HttpResponseRedirect(request.path)
        return super().response_change(request, obj)

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("schema_name", default_schema_name())
        return initial

    def get_fields(self, request, obj=None):
        if obj is None:
            return ("schema_name", "jobs")
        return self.fields

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        instances = formset.save(commit=False)
        for instance in instances:
            if isinstance(instance, SourceFile) and instance.upload:
                instance.save()
                instance.checksum = self._checksum(instance.upload.path)
                instance.save(update_fields=["checksum"])
            else:
                instance.save()
        for instance in formset.deleted_objects:
            instance.delete()
        formset.save_m2m()

    @staticmethod
    def _checksum(file_path):
        digest = sha256()
        with open(file_path, "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    @admin.display(description="Chemicals per map in this schema")
    def schema_contents(self, obj):
        if not obj or not obj.pk:
            return ""
        try:
            with BuildDB(schema=obj.schema_name) as db:
                if not db.schema_exists(obj.schema_name):
                    return "schema not created yet"
                counts = map_counts(db)
                total = db.count("chemicals")
        except Exception as error:
            return "unavailable: %s" % error
        parts = ["%s: %d" % (name, count) for name, count in sorted(counts.items())]
        return "%d chemicals; %s" % (total, ", ".join(parts))

    @admin.display(description="Log")
    def log(self, obj):
        text = _tail(obj.log_path) if obj else ""
        if not text:
            return "no log yet"
        return format_html("<pre style='max-height:24em;overflow:auto'>{}</pre>", text)

    @admin.action(description="Start build")
    def start_build_action(self, request, queryset):
        for run in queryset:
            if run.is_busy:
                self.message_user(
                    request, "%s is already running." % run.schema_name, messages.WARNING
                )
                continue
            if not run.sources.exists():
                self.message_user(
                    request, "%s has no source files." % run.schema_name, messages.ERROR
                )
                continue
            pid, log_path = start_build(run, jobs=run.jobs)
            self.message_user(
                request,
                "Building %s as pid %d. Progress shows up in the steps below; the log is %s."
                % (run.schema_name, pid, log_path),
            )

    @admin.action(description="Rebuild chemmaps_dev from this schema")
    def rebuild_dev_action(self, request, queryset):
        for run in queryset:
            if run.status not in (BuildRun.READY, BuildRun.PROMOTED):
                self.message_user(
                    request, "%s is not ready yet." % run.schema_name, messages.ERROR
                )
                continue
            pid, log_path = start_script(run, "sample-dev-db.sh", ["--schema", run.schema_name])
            self.message_user(
                request,
                "Sampling %s into chemmaps_dev as pid %d. Log: %s"
                % (run.schema_name, pid, log_path),
            )

    def _promote_one(self, request, run):
        if not request.user.is_superuser:
            self.message_user(request, "Only a superuser can promote.", messages.ERROR)
            return
        if run.status != BuildRun.READY:
            self.message_user(
                request, "%s is not ready yet." % run.schema_name, messages.ERROR
            )
            return
        pid, log_path = start_script(run, "promote-schema.sh", [run.schema_name])
        run.status = BuildRun.PROMOTED
        run.save(update_fields=["status"])
        self.message_user(
            request,
            "Promoting %s as pid %d. Log: %s" % (run.schema_name, pid, log_path),
        )

    @admin.action(description="Promote this schema to production")
    def promote_action(self, request, queryset):
        for run in queryset:
            self._promote_one(request, run)

    @admin.action(description="Clear failed steps so the next start resumes")
    def reset_failed_action(self, request, queryset):
        for run in queryset:
            run.steps.filter(status=BuildStep.FAILED).update(
                status=BuildStep.PENDING, message="", rows_done=0
            )
            if run.status in (BuildRun.FAILED, BuildRun.RUNNING):
                run.status = BuildRun.DRAFT
                run.save(update_fields=["status"])
        self.message_user(request, "Failed steps cleared.")


class ReadOnlyAdmin(admin.ModelAdmin):
    """The site owns these tables. The admin only looks at them."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Chemical)
class ChemicalAdmin(ReadOnlyAdmin):
    list_display = ("dsstox_id", "drugbank_id", "name", "casn", "inchikey")
    search_fields = ("dsstox_id", "drugbank_id", "casn", "inchikey", "name")
    list_per_page = 50


@admin.register(ChemicalDescription)
class ChemicalDescriptionAdmin(ReadOnlyAdmin):
    list_display = ("inchikey", "map_name")
    list_filter = ("map_name",)
    search_fields = ("inchikey",)
    list_per_page = 50
