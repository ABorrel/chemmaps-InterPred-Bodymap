"""
Drive a BuildRun through its steps.

The runner owns the bookkeeping: one BuildStep row per step, a log file, and
the worker pool the expensive steps borrow. A step that already finished is
skipped, so rerunning the command resumes a build rather than restarting it.
"""

from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from os import makedirs, path, remove
from traceback import format_exc

from django.utils import timezone

from django_server.db_config import temp_root

from .DBrequest import BuildDB
from .models import BuildRun, BuildStep
from .steps import STEPS

PROGRESS_EVERY = 5000


def workdir_for(run):
    return path.join(temp_root(), "builds", run.schema_name)


class BuildContext:
    """What a step is handed: the database, the workspace, and progress hooks."""

    def __init__(self, run, db, step, jobs, log):
        self.run = run
        self.db = db
        self.step = step
        self.jobs = max(int(jobs or 1), 1)
        self._log = log
        self._last_progress = 0
        self.workdir = workdir_for(run)
        makedirs(self.workdir, exist_ok=True)

    def subdir(self, name):
        folder = path.join(self.workdir, name)
        makedirs(folder, exist_ok=True)
        return folder + path.sep

    def fresh(self, folder, name):
        """
        The path an external program is about to write, with any older file of
        that name removed first.

        Build folders are reused across chunks and across restarts, so a
        leftover file would be read back as the program's output on any run
        where it writes nothing.
        """
        p_out = path.join(folder, name)
        if path.exists(p_out):
            remove(p_out)
        return p_out

    def log(self, message):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = "%s %s %s\n" % (stamp, self.step.name, message)
        self._log.write(line)
        self._log.flush()

    def start_source(self, label):
        self.log("reading %s" % label)

    def progress(self, rows_done):
        self.step.rows_done = rows_done
        if rows_done - self._last_progress >= PROGRESS_EVERY or rows_done == 0:
            self._last_progress = rows_done
            self.log("%d of %d" % (rows_done, self.step.rows_total))
        self.step.save(update_fields=["rows_done", "rows_total"])

    def map(self, function, payload, workers=None):
        """
        Run one chunk across worker processes. One process is kept in-line so a
        small build, and the tests, do not pay for a pool.
        """
        count = min(workers or self.jobs, len(payload)) or 1
        if count == 1:
            return [function(item) for item in payload]
        with ProcessPoolExecutor(max_workers=count) as pool:
            return list(pool.map(function, payload))


def ensure_steps(run):
    for position, (name, _function) in enumerate(STEPS):
        BuildStep.objects.get_or_create(
            run=run, name=name, defaults={"position": position}
        )
    return list(run.steps.order_by("position"))


def steps_to_run(status_by_name, only=None):
    """
    Names of the steps a start would actually execute.

    A step that is already done is skipped, which is what makes a rerun resume
    instead of starting over. --only narrows the walk without reordering it.
    """
    chosen = []
    for name, _function in STEPS:
        if only and name not in only:
            continue
        if status_by_name.get(name) == BuildStep.DONE:
            continue
        chosen.append(name)
    return chosen


def run_build(run, jobs=None, only=None, stdout=None):
    """
    Walk the steps in order. Returns True when the run reaches the end.

    A failing step marks itself and the run failed and stops the walk; the
    steps before it stay done, so a rerun starts at the one that broke.
    """
    ensure_steps(run)
    jobs = jobs or run.jobs
    workdir = workdir_for(run)
    makedirs(workdir, exist_ok=True)
    log_path = path.join(workdir, "build.log")

    run.status = BuildRun.RUNNING
    run.started_at = run.started_at or timezone.now()
    run.log_path = log_path
    run.message = ""
    run.save(update_fields=["status", "started_at", "log_path", "message"])

    db = BuildDB(schema=run.schema_name)
    wanted = steps_to_run(
        dict(run.steps.values_list("name", "status")), only=only
    )
    with open(log_path, "a") as log:
        try:
            for name, function in STEPS:
                if name not in wanted:
                    continue
                step = run.steps.get(name=name)

                step.status = BuildStep.RUNNING
                step.started_at = timezone.now()
                step.finished_at = None
                step.message = ""
                step.save(update_fields=["status", "started_at", "finished_at", "message"])

                context = BuildContext(run, db, step, jobs, log)
                context.log("start")
                try:
                    message = function(context)
                except Exception as error:
                    db.close()
                    step.status = BuildStep.FAILED
                    step.finished_at = timezone.now()
                    step.message = str(error)
                    step.save()
                    log.write(format_exc())
                    log.flush()
                    run.status = BuildRun.FAILED
                    run.message = "%s failed: %s" % (name, error)
                    run.finished_at = timezone.now()
                    run.save(update_fields=["status", "message", "finished_at"])
                    if stdout:
                        stdout.write("%s failed: %s\n" % (name, error))
                    return False

                step.status = BuildStep.DONE
                step.finished_at = timezone.now()
                step.message = message or ""
                step.save()
                context.log("done: %s" % (message or ""))
                if stdout:
                    stdout.write("%s: %s\n" % (name, message or "done"))
        finally:
            db.close()

    run.status = BuildRun.READY
    run.finished_at = timezone.now()
    run.message = "Schema %s is ready" % run.schema_name
    run.save(update_fields=["status", "finished_at", "message"])
    return True
