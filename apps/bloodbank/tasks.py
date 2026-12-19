from celery import shared_task

from apps.core.jobs import each_hospital

from . import bank


@shared_task
def tidy_blood_bank():
    """Put back blood held for a patient whose sample is now too old to trust."""
    return each_hospital(bank.release_stale)
