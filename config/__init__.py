from .celery import app as celery_app  # so @shared_task uses our settings

__all__ = ["celery_app"]
