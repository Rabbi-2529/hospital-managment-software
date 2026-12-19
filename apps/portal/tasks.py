from celery import shared_task

from apps.core.jobs import each_hospital

from .paying import settle_open, tidy


@shared_task
def check_online_payments():
    each_hospital(tidy)
    return each_hospital(settle_open)
