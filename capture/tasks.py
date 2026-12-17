"""Jobs for the background worker."""

from celery import shared_task

from core.tenancy import tenant

from . import gemini, reading
from .models import Reading


@shared_task(bind=True, max_retries=4)
def read_document(self, org_id, reading_id):
    with tenant(org_id):
        row = (
            Reading.objects.select_related("document", "organisation", "asked_by")
            .filter(pk=reading_id, status=Reading.Status.WAITING)
            .first()
        )
        if row is None:  # already done, or given up on
            return
        try:
            reading.read(row)
        except gemini.Busy as e:
            if self.request.retries >= self.max_retries:
                reading.fail(row, reading.BUSY)
                raise
            raise self.retry(exc=e, countdown=20 * 2**self.request.retries) from e
        except Exception:  # a bad key, an unusable answer or a bug: tell the person, and log it
            reading.fail(row, reading.NOT_WORKING)
            raise
