"""The background worker. Start it with: uv run celery -A config worker"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("smeltmark")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
