"""
Build one schema from the sources attached to a BuildRun.

    manage.py build_schema 3 --jobs 8

The admin launches this detached, but it is meant to be runnable by hand: a
build that dies overnight is resumed by running the same line again.
"""

from django.core.management.base import BaseCommand, CommandError

from dbbuild.models import BuildRun
from dbbuild.runner import run_build
from dbbuild.steps import STEP_NAMES


class Command(BaseCommand):
    help = "Rebuild the chemical tables of one BuildRun into its own schema."

    def add_arguments(self, parser):
        parser.add_argument("run_id", type=int)
        parser.add_argument(
            "--jobs",
            type=int,
            default=None,
            help="Worker processes for the descriptor and OPERA steps.",
        )
        parser.add_argument(
            "--only",
            action="append",
            choices=list(STEP_NAMES),
            help="Run just these steps. Repeatable.",
        )
        parser.add_argument(
            "--restart",
            action="store_true",
            help="Clear step state first, so every step runs again.",
        )

    def handle(self, *args, **options):
        try:
            run = BuildRun.objects.get(pk=options["run_id"])
        except BuildRun.DoesNotExist:
            raise CommandError("No build run with id %s" % options["run_id"])

        if options["restart"]:
            run.steps.all().delete()

        self.stdout.write("Building %s" % run.schema_name)
        ready = run_build(
            run,
            jobs=options["jobs"],
            only=options["only"],
            stdout=self.stdout,
        )
        if not ready:
            raise CommandError(run.message or "build failed")
        self.stdout.write(self.style.SUCCESS(run.message))
