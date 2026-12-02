"""
Start the long running jobs outside the request.

A rebuild runs for hours, so the admin never waits on one. Each launcher spawns
a detached process in its own session and returns; the work reports back
through BuildStep rows and the run's log file.
"""

import sys
from os import environ, makedirs, path
from subprocess import DEVNULL, Popen

from django.conf import settings

from django_server.db_config import database_ini_path, project_root, temp_root

from .runner import workdir_for


def _environment():
    env = dict(environ)
    env.setdefault("DJANGO_SETTINGS_MODULE", settings.SETTINGS_MODULE)
    env.setdefault("CHEMMAPS_DB_CONFIG", database_ini_path())
    env.setdefault("CHEMMAPS_TEMP", temp_root())
    return env


def _spawn(arguments, log_path, cwd=None):
    makedirs(path.dirname(log_path), exist_ok=True)
    handle = open(log_path, "a")
    try:
        process = Popen(
            arguments,
            cwd=cwd or project_root(),
            env=_environment(),
            stdin=DEVNULL,
            stdout=handle,
            stderr=handle,
            start_new_session=True,
        )
    finally:
        handle.close()
    return process.pid


def start_build(run, jobs=None):
    log_path = path.join(workdir_for(run), "build.log")
    arguments = [
        sys.executable,
        path.join(project_root(), "manage.py"),
        "build_schema",
        str(run.pk),
        "--settings=%s" % settings.SETTINGS_MODULE,
    ]
    if jobs:
        arguments += ["--jobs", str(jobs)]
    return _spawn(arguments, log_path), log_path


def start_script(run, script, arguments):
    """Run one of the scripts/ shell helpers against this run's schema."""
    log_path = path.join(workdir_for(run), "%s.log" % path.basename(script).split(".")[0])
    command = [path.join(project_root(), "scripts", script)] + list(arguments)
    return _spawn(command, log_path), log_path
