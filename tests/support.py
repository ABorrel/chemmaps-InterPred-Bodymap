"""Path and Django setup shared by the django_dev unittest suite."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_django_ready = False


def use_repo_root():
    os.chdir(ROOT)


def ensure_django():
    global _django_ready
    if _django_ready:
        return
    use_repo_root()
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings.local")
    import django
    django.setup()
    _django_ready = True
